"""Original local models on the modular project's persistent retrieval stores.

This adapter never calls the legacy retrieval HTTP service. Chroma provides dense
recall; the upstream BM25Indexer provides lexical recall. SCAT contributes exact
identifier matching, candidate fusion and its pinned Qwen3 reranker.
"""
from __future__ import annotations

import json
import math
import threading
from pathlib import Path

PROFILE = "bge-m3-qwen3-06b/1"
BGE_REVISION = "5617a9f61b028005a4858fdac845db406aefb181"
QWEN_REVISION = "e61197ed45024b0ed8a2d74b80b4d909f1255473"


def build_sparse_index(indexer, stats, collection):
    """Linear posting-list construction, identical to upstream build's format."""
    if not stats:
        raise ValueError("empty_sparse_corpus")
    indexer._validate_term_stats(stats)
    index = {}
    for stat in stats:
        if stat["doc_length"] <= 0:
            raise ValueError("empty_sparse_document")
        for term, tf in stat["term_frequencies"].items():
            entry = index.setdefault(term, {"postings": []})
            entry["postings"].append({"chunk_id": stat["chunk_id"], "tf": tf,
                                      "doc_length": stat["doc_length"]})
    for entry in index.values():
        entry["df"] = len(entry["postings"])
        entry["idf"] = indexer._calculate_idf(len(stats), entry["df"])
    indexer._index = index
    indexer._metadata = {"num_docs": len(stats),
                          "avg_doc_length": sum(s["doc_length"] for s in stats) / len(stats),
                          "total_terms": len(index), "collection": collection}
    indexer._save(collection)


def context(config):
    from src.core.settings import load_settings
    from src.ingestion.prepared_chunks import collection_paths, load_prepared_corpus
    from src.ingestion.storage.bm25_indexer import BM25Indexer
    from src.libs.vector_store.chroma_store import ChromaStore

    root = Path(config["rag_project_root"]).resolve(strict=True)
    if config.get("model_profile") != PROFILE:
        raise ValueError("unapproved_model_profile")
    paths = [(root / config[k]).resolve(strict=True) for k in ("corpus", "settings")]
    if any(not p.is_relative_to(root) for p in paths):
        raise ValueError("inputs_outside_modular_project")
    settings = load_settings(paths[1])
    if settings.vector_store.provider != "chroma":
        raise ValueError("chroma_required")
    manifest, records = load_prepared_corpus(paths[0], config["corpus_sha256"])
    receipt, sparse_dir = collection_paths(config["collection"])
    indexer = BM25Indexer(str(sparse_dir), k1=.8, b=.3)
    store = ChromaStore(settings, collection_name=config["collection"])
    return manifest, records, receipt, indexer, store


def model_identity(config):
    """Pin model artifacts and all code participating in the snapshot."""
    from rag_retrieval import baseline, candidates, enhancements, ranking, rerank_comparison
    from rag_retrieval.production import digest
    from src.ingestion import prepared_chunks
    from src.ingestion.embedding import sparse_encoder
    from src.ingestion.storage import bm25_indexer
    from src.libs.vector_store import chroma_store

    bge = Path(config["embedding_model"]).resolve(strict=True)
    if bge.name != "bge-m3-" + BGE_REVISION:
        raise ValueError("embedding_revision_mismatch")
    manifest_path = Path(config["model_manifest"]).resolve(strict=True)
    if digest(manifest_path) != config["model_manifest_sha256"]:
        raise ValueError("reranker_manifest_mismatch")
    manifest = json.loads(manifest_path.read_text())
    if manifest["huggingface_revision"] != QWEN_REVISION:
        raise ValueError("reranker_revision_mismatch")
    for item in manifest["files"]:
        path = (Path(manifest["destination"]) / item["path"]).resolve(strict=True)
        if not path.is_relative_to(Path(manifest["destination"]).resolve()):
            raise ValueError("model_file_outside_directory")
        if path.stat().st_size != item["size"] or digest(path) != item["sha256"]:
            raise ValueError("reranker_file_mismatch")
    files = {str(p.relative_to(bge)): digest(p) for p in sorted(bge.rglob("*"))
             if p.is_file() and ".cache" not in p.parts}
    code = [baseline, candidates, enhancements, ranking, rerank_comparison,
            prepared_chunks, bm25_indexer, sparse_encoder, chroma_store]
    return {"profile": PROFILE, "embedding_revision": BGE_REVISION,
            "embedding_files": files, "reranker_manifest_sha256": digest(manifest_path),
            "code_sha256": {m.__name__: digest(m.__file__) for m in code},
            "adapter_sha256": digest(__file__),
            "candidate_policy": "rrf200_dense2_source_top100",
            "ranking_policy": "rank_rrf_4_1_k20",
            "lexical_backend": "upstream BM25Indexer (k1=.8,b=.3); SparseEncoder default",
            "embedding_input": "SCAT Chunk.retrieval_text(); normalized"}, manifest


def import_cached_corpus(config):
    """Build a separate immutable collection from verified original vectors."""
    import numpy as np
    from sentence_transformers import SentenceTransformer

    from rag_retrieval.production import digest
    from rag_retrieval.runtime import load_chunk_records
    from src.core.types import Chunk
    from src.ingestion.embedding.sparse_encoder import SparseEncoder
    from src.ingestion.prepared_chunks import (
        atomic_json,
        canonical,
        collection_lock,
        verify_indexes,
    )

    identity, _ = model_identity(config)
    manifest, records, receipt_path, indexer, store = context(config)
    root = Path(config["rag_project_root"])
    chunks, _ = load_chunk_records(root / config["corpus"])
    cache = Path(config["embedding_cache"])
    if digest(cache) != config["embedding_cache_sha256"]:
        raise ValueError("vector_cache_hash_mismatch")
    vectors = np.load(cache, mmap_mode="r", allow_pickle=False)
    if vectors.shape != (len(chunks), 1024) or not np.isfinite(vectors).all():
        raise ValueError("invalid_vector_cache")
    if not np.allclose(np.linalg.norm(vectors, axis=1), 1, atol=.002):
        raise ValueError("unnormalized_vector_cache")
    with collection_lock(receipt_path):
        if receipt_path.exists():
            receipt = json.loads(receipt_path.read_text())
            if (receipt.get("status") != "ready" or receipt.get("manifest") != manifest
                    or receipt.get("model_identity") != identity
                    or receipt.get("embedding_cache_sha256") != digest(cache)):
                raise ValueError("immutable_snapshot_mismatch")
            verify_indexes(store, indexer, config["collection"], records)
            return receipt
        if store.collection.count() or indexer._get_index_path(config["collection"]).exists():
            raise ValueError("collection_without_receipt")
        # Validate cache representation against independently encoded, spread-out rows.
        model = SentenceTransformer(config["embedding_model"], device="cuda", local_files_only=True)
        sample = sorted({0, len(chunks) // 2, len(chunks) - 1})
        actual = model.encode([chunks[i].retrieval_text() for i in sample],
                              normalize_embeddings=True, show_progress_bar=False)
        if not np.allclose(actual, vectors[sample], atol=.001, rtol=.02):
            raise ValueError("vector_cache_model_or_order_mismatch")
        receipt = {"status": "building", "manifest": manifest, "model_identity": identity,
                   "collection": config["collection"], "embedding_cache_sha256": digest(cache),
                   "cache_reencoding_sample_rows": sample}
        atomic_json(receipt_path, receipt)
        try:
            objects = [Chunk(id=r["chunk_id"], text=c.retrieval_text(),
                             metadata={"source_path": r.get("source_path") or r["source_id"]})
                       for r, c in zip(records, chunks, strict=True)]
            stats = SparseEncoder().encode(objects)
            for start in range(0, len(records), 64):
                batch = records[start:start + 64]
                store.upsert([{"id": row["chunk_id"], "vector": vectors[start + i].tolist(),
                               "metadata": {"text": row["text"], "source_id": row["source_id"],
                                            "_scat_record_json": canonical(row)}}
                              for i, row in enumerate(batch)])
            build_sparse_index(indexer, stats, config["collection"])
            verify_indexes(store, indexer, config["collection"], records)
            receipt["bm25_sha256"] = digest(indexer._get_index_path(config["collection"]))
            receipt["status"] = "ready"
            atomic_json(receipt_path, receipt)
        except Exception:
            receipt["status"] = "failed"
            atomic_json(receipt_path, receipt)
            raise
    return receipt


class OriginalModelRetriever:
    def __init__(self, config):
        from sentence_transformers import SentenceTransformer

        from rag_retrieval.production import digest
        from rag_retrieval.rerank_comparison import Qwen3Reranker
        from rag_retrieval.runtime import load_chunk_records
        from src.ingestion.embedding.sparse_encoder import SparseEncoder
        from src.ingestion.prepared_chunks import verify_indexes

        identity, model_manifest = model_identity(config)
        manifest, records, receipt_path, self.indexer, self.store = context(config)
        receipt = json.loads(receipt_path.read_text())
        if (receipt.get("status") != "ready" or receipt.get("manifest") != manifest
                or receipt.get("model_identity") != identity
                or receipt.get("bm25_sha256") != digest(self.indexer._get_index_path(config["collection"]))):
            raise ValueError("snapshot_not_ready_or_changed")
        verify_indexes(self.store, self.indexer, config["collection"], records)
        self.records = {r["chunk_id"]: r for r in records}
        self.chunks, _ = load_chunk_records(Path(config["rag_project_root"]) / config["corpus"])
        self.by_id = {c.chunk_id: c for c in self.chunks}
        self.tokenizer = SparseEncoder()
        self.model = SentenceTransformer(config["embedding_model"], device="cuda", local_files_only=True)
        self.reranker = Qwen3Reranker(model_manifest["destination"], batch_size=4, max_length=2048)
        self.lock = threading.Lock()
        self.last_audit = {}
        scores, info = self.reranker.score("What is the capital of China?",
                                          ["Beijing is the capital of China.", "Water is a liquid."])
        if scores[0] <= scores[1] or info["truncated_pairs"]:
            raise ValueError("reranker_smoke_failed")

    def search(self, query, limit=10):
        from rag_retrieval.candidates import WEIGHTED_POLICY, select_candidates
        from rag_retrieval.enhancements import rank_exact_identifier_matches
        from rag_retrieval.ranking import RRF_RANKING, rank_candidates
        from rag_retrieval.runtime import M8_RRF_PROFILE

        if not isinstance(query, str) or not 1 <= len(query.strip()) <= 1000:
            raise ValueError("invalid_query")
        if type(limit) is not int or not 1 <= limit <= 10:
            raise ValueError("invalid_limit")
        query = " ".join(query.split())
        with self.lock:
            vector = self.model.encode([query], normalize_embeddings=True, show_progress_bar=False)[0]
            dense = [r["id"] for r in self.store.query(vector.tolist(), top_k=200)]
            terms = self.tokenizer._tokenize(query)
            lexical = [r["chunk_id"] for r in self.indexer.query(terms, top_k=200)] if terms else []
            exact = [cid for cid, _ in rank_exact_identifier_matches(query, self.chunks, limit=200)]
            selected = select_candidates(query=query, dense=dense, lexical=lexical, exact=exact,
                                         chunks_by_id=self.by_id, profile=M8_RRF_PROFILE,
                                         policy=WEIGHTED_POLICY, limit=100)
            scores, info = self.reranker.score(query, [self.by_id[c].retrieval_text() for c in selected.ids])
            if info["truncated_pairs"] or any(not math.isfinite(s) for s in scores):
                raise ValueError("reranker_output_or_budget_invalid")
            ranked = rank_candidates(selected.ids, scores, RRF_RANKING)
            score_map = dict(zip(selected.ids, scores, strict=True))
            self.last_audit = {"candidate_count": len(selected.ids), "rerank": info,
                               "candidate_signals": selected.signals,
                               "score_semantics": "raw Qwen relevance; rank uses rank_rrf_4_1_k20"}
            return [{**self.records[cid], "score": score_map[cid]} for cid in ranked[:limit]]
