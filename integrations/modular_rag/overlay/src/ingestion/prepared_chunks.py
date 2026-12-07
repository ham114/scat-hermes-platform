"""Import frozen Docling/SCAT chunks without rewriting text or evidence IDs.

Collections are immutable corpus/model snapshots. A different input or model
requires a new collection. The ready receipt is published after both indexes
and a full provenance round trip have been verified.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import math
import re
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from src.core.settings import resolve_path
from src.core.types import Chunk

CONTRACT = "prepared-chunks/1.0"


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def validate_records(records: list[dict]) -> None:
    if not records:
        raise ValueError("empty_corpus")
    ids = set()
    for row in records:
        for key in ("chunk_id", "source_id", "source_version", "text", "text_sha256"):
            if not isinstance(row.get(key), str) or not row[key].strip():
                raise ValueError("invalid_chunk_field:" + key)
        if row["chunk_id"] in ids:
            raise ValueError("duplicate_chunk_id:" + row["chunk_id"])
        ids.add(row["chunk_id"])
        if digest(row["text"].encode()) != row["text_sha256"]:
            raise ValueError("text_hash_mismatch:" + row["chunk_id"])
        if not isinstance(row.get("locator"), dict) or not row["locator"]:
            raise ValueError("missing_locator:" + row["chunk_id"])
        if not isinstance(row.get("section_path"), list):
            raise ValueError("invalid_section_path:" + row["chunk_id"])
    canonical(records)


def load_prepared_corpus(path: str | Path, expected_sha256: str) -> tuple[dict, list[dict]]:
    raw = Path(path).read_bytes()
    if digest(raw) != expected_sha256:
        raise ValueError("corpus_hash_mismatch")
    records = [json.loads(line) for line in raw.decode("utf-8").splitlines() if line.strip()]
    validate_records(records)
    return {
        "schema_version": CONTRACT,
        "corpus_sha256": expected_sha256,
        "records_sha256": digest(canonical(records).encode()),
        "chunk_count": len(records),
    }, records


def validate_manifest(manifest: dict, records: list[dict]) -> None:
    validate_records(records)
    if (manifest.get("schema_version") != CONTRACT
        or manifest.get("chunk_count") != len(records)
        or manifest.get("records_sha256") != digest(canonical(records).encode())
        or not re.fullmatch(r"[a-f0-9]{64}", manifest.get("corpus_sha256", ""))):
        raise ValueError("manifest_mismatch")


def collection_paths(collection: str) -> tuple[Path, Path]:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{1,61}[A-Za-z0-9]", collection):
        raise ValueError("invalid_collection_name")
    return (resolve_path(f"data/prepared_collections/{collection}.json"),
            resolve_path(f"data/db/bm25/{collection}"))


def index_identity(settings) -> dict:
    # No keys or generation-model configuration enter a receipt.
    embedding = {key: getattr(settings.embedding, key) for key in ("provider", "model", "dimensions")}
    files = [Path(__file__), resolve_path("src/libs/embedding/local_bge_embedding.py"),
             resolve_path("src/ingestion/embedding/sparse_encoder.py"),
             resolve_path("src/ingestion/storage/bm25_indexer.py")]
    return {"embedding": embedding, "code_sha256": {p.name: digest(p.read_bytes()) for p in files}}


def atomic_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".writing")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


@contextmanager
def collection_lock(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def verify_indexes(store, indexer, collection: str, records: list[dict]) -> None:
    if store.collection.count() != len(records):
        raise ValueError("vector_count_mismatch")
    if not indexer.load(collection):
        raise ValueError("bm25_index_missing")
    sparse_ids = {p["chunk_id"] for term in indexer._index.values() for p in term["postings"]}
    if sparse_ids != {row["chunk_id"] for row in records}:
        raise ValueError("bm25_id_set_mismatch")
    for offset in range(0, len(records), 64):
        batch = records[offset:offset + 64]
        stored = store.get_by_ids([row["chunk_id"] for row in batch])
        for expected, actual in zip(batch, stored, strict=True):
            if (not actual or actual["id"] != expected["chunk_id"]
                or actual["text"] != expected["text"]
                or json.loads(actual["metadata"]["_scat_record_json"]) != expected):
                raise ValueError("stored_evidence_mismatch:" + expected["chunk_id"])


class PreparedChunkImporter:
    def __init__(self, settings):
        if settings.embedding.provider != "local_bge" or settings.vector_store.provider != "chroma":
            raise ValueError("prepared_import_requires_local_bge_and_chroma")
        self.settings = settings

    def ingest_chunks(self, manifest: dict, chunks: list[dict], collection: str) -> dict:
        """Validate a complete frozen corpus, then import it as a new collection.

        Call load_prepared_corpus to obtain the manifest and chunks. Repeating
        the same import verifies both indexes and returns skipped=True.
        """
        validate_manifest(manifest, chunks)
        receipt_path, bm25_dir = collection_paths(collection)
        identity = index_identity(self.settings)
        from src.ingestion.embedding.sparse_encoder import SparseEncoder
        from src.ingestion.storage.bm25_indexer import BM25Indexer
        from src.libs.embedding.embedding_factory import EmbeddingFactory
        from src.libs.embedding.local_bge_embedding import _load_model
        from src.libs.vector_store.vector_store_factory import VectorStoreFactory

        with collection_lock(receipt_path):
            indexer = BM25Indexer(index_dir=str(bm25_dir))
            if receipt_path.exists():
                receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
                if receipt.get("status") != "ready":
                    raise ValueError("incomplete_collection_use_new_name")
                if receipt["manifest"] != manifest or receipt["index_identity"] != identity:
                    raise ValueError("immutable_collection_identity_mismatch")
                store = VectorStoreFactory.create(self.settings, collection_name=collection)
                verify_indexes(store, indexer, collection, chunks)
                return {**receipt, "skipped": True}

            # Validate token budgets before creating or modifying an index.
            model = _load_model(self.settings.embedding.model)
            lengths = model.tokenizer([r["text"] for r in chunks], truncation=False, return_length=True)["length"]
            if any(n > model.max_seq_length for n in lengths):
                raise ValueError("chunk_exceeds_embedding_token_budget")
            store = VectorStoreFactory.create(self.settings, collection_name=collection)
            if store.collection.count() or indexer._get_index_path(collection).exists():
                raise ValueError("collection_exists_without_receipt")
            receipt = {"status": "building", "collection": collection, "manifest": manifest,
                       "index_identity": identity, "max_input_tokens": max(lengths),
                       "created_at": datetime.now(timezone.utc).isoformat()}
            atomic_json(receipt_path, receipt)
            try:
                encoder = EmbeddingFactory.create(self.settings)
                objects = []
                for i, row in enumerate(chunks):
                    metadata = {"source_path": row.get("source_path") or row["source_id"],
                                "source_ref": row["source_id"] + "@" + row["source_version"],
                                "source_id": row["source_id"], "source_version": row["source_version"],
                                "text_sha256": row["text_sha256"], "chunk_index": i,
                                "chunk_id": row["chunk_id"], "text": row["text"],
                                "_scat_record_json": canonical(row)}
                    if isinstance(row.get("page_start"), int):
                        metadata["page"] = row["page_start"]
                    objects.append(Chunk(id=row["chunk_id"], text=row["text"], metadata=metadata))
                sparse = SparseEncoder().encode(objects)
                if any(stat["doc_length"] <= 0 for stat in sparse):
                    raise ValueError("empty_sparse_document")
                for start in range(0, len(objects), 16):
                    batch = objects[start:start + 16]
                    vectors = encoder.embed([obj.text for obj in batch])
                    if len(vectors) != len(batch) or any(
                        len(v) != self.settings.embedding.dimensions or not all(math.isfinite(x) for x in v)
                        for v in vectors
                    ):
                        raise ValueError("invalid_embedding_batch")
                    store.upsert([{"id": obj.id, "vector": v, "metadata": obj.metadata}
                                  for obj, v in zip(batch, vectors, strict=True)])
                    print(f"Imported {min(start + 16, len(objects))}/{len(objects)} chunks", flush=True)
                indexer.build(sparse, collection=collection)
                verify_indexes(store, indexer, collection, chunks)
                atomic_json(receipt_path.with_suffix(".records.json"), {"chunks": chunks})
                receipt["status"] = "ready"
                atomic_json(receipt_path, receipt)
                return {**receipt, "skipped": False}
            except Exception:
                receipt["status"] = "failed"
                atomic_json(receipt_path, receipt)
                raise
