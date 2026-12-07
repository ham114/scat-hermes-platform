"""Frozen SCAT evidence-group evaluation against the modular retriever.

No generation, LLM judge or relabeling occurs here. Every evidence group must
be complete; alternatives within a group are OR, IDs within an alternative AND.
"""
from __future__ import annotations

import dataclasses
import json
import statistics
import time

from src.ingestion.prepared_chunks import (
    collection_paths,
    index_identity,
    validate_manifest,
)


def evidence_groups(case: dict) -> list[dict]:
    if "document_claim_groups" in case:
        groups = case["document_claim_groups"]
    elif "evidence_groups" in case:
        groups = [{"group_id": f"evidence-{i + 1}", "alternatives": [ids]}
                  for i, ids in enumerate(case["evidence_groups"])]
    elif "claims" in case:
        groups = [{"group_id": f"claim-{i + 1}",
                   "alternatives": [list(dict.fromkeys(e["chunk_id"] for e in claim["evidence"]))]}
                  for i, claim in enumerate(case["claims"])]
    else:
        raise ValueError("missing_explicit_evidence_groups")
    if not groups:
        raise ValueError("empty_evidence_groups")
    for group in groups:
        if group.get("mode", "any-alternative") != "any-alternative":
            raise ValueError("unsupported_group_mode")
        if not group.get("alternatives") or any(not a for a in group["alternatives"]):
            raise ValueError("empty_evidence_alternative")
    return groups


def score_groups(groups: list[dict], ranked_ids: list[str]) -> dict:
    if len(set(ranked_ids)) != len(ranked_ids):
        raise ValueError("duplicate_ranked_ids")
    positions = {cid: i + 1 for i, cid in enumerate(ranked_ids)}
    ranks = []
    for group in groups:
        completions = [max(positions[cid] for cid in alt)
                       for alt in group["alternatives"] if set(alt) <= set(positions)]
        ranks.append(min(completions) if completions else None)
    if not ranks:
        raise ValueError("empty_evidence_groups")
    result = {"group_completion_ranks": ranks}
    for k in (5, 10):
        count = sum(rank is not None and rank <= k for rank in ranks)
        result[f"group_recall_at_{k}"] = count / len(ranks)
        result[f"complete_at_{k}"] = count == len(ranks)
        result[f"any_at_{k}"] = count > 0
    completed = [r for r in ranks if r is not None]
    result["first_group_reciprocal_rank"] = 1 / min(completed) if completed else 0.0
    return result


def validate_dataset(dataset: dict, manifest: dict, records: list[dict], labels: dict | None = None) -> list[dict]:
    validate_manifest(manifest, records)
    if dataset.get("corpus_sha256") != manifest["corpus_sha256"]:
        raise ValueError("dataset_corpus_hash_mismatch")
    cases = dataset.get("cases", [])
    if not cases:
        raise ValueError("empty_dataset")
    by_id = {r["chunk_id"]: r for r in records}
    extras = {}
    if labels is not None:
        if labels.get("corpus_sha256") != manifest["corpus_sha256"]:
            raise ValueError("labels_corpus_hash_mismatch")
        extras = {c["case_id"]: c for c in labels["cases"]}
        if len(extras) != len(labels["cases"]) or set(extras) != {c["case_id"] for c in cases}:
            raise ValueError("label_case_set_mismatch")
    prepared, seen = [], set()
    for original in cases:
        case = {**original, **extras.get(original.get("case_id"), {})}
        cid = case.get("case_id", case.get("qid"))
        if not cid or cid in seen or not case.get("question", "").strip():
            raise ValueError("invalid_or_duplicate_case")
        seen.add(cid)
        groups = evidence_groups(case)
        evidence_ids = {chunk for g in groups for alt in g["alternatives"] for chunk in alt}
        if evidence_ids - set(by_id):
            raise ValueError("unknown_evidence_chunk:" + cid)
        refs = [e for g in groups for e in g.get("audit", {}).get("original_evidence", [])]
        refs += [e for claim in case.get("claims", []) for e in claim.get("evidence", [])]
        for ref in refs:
            row = by_id[ref["chunk_id"]]
            for key in ("source_id", "source_version", "text_sha256"):
                if key in ref and ref[key] != row[key]:
                    raise ValueError("evidence_identity_mismatch:" + cid)
            if "quote" in ref:
                start, end = ref.get("start_char"), ref.get("end_char")
                if not isinstance(start, int) or not isinstance(end, int) or not 0 <= start < end <= len(row["text"]) or row["text"][start:end] != ref["quote"]:
                    raise ValueError("evidence_quote_mismatch:" + cid)
        prepared.append({**case, "case_id": cid, "document_claim_groups": groups})
    return prepared


class PreparedRetriever:
    """Expose upstream hybrid retrieval while restoring lossless SCAT records."""
    def __init__(self, settings, collection: str, manifest: dict, records: list[dict]):
        from src.core.query_engine.dense_retriever import create_dense_retriever
        from src.core.query_engine.hybrid_search import create_hybrid_search
        from src.core.query_engine.query_processor import QueryProcessor
        from src.core.query_engine.sparse_retriever import create_sparse_retriever
        from src.ingestion.storage.bm25_indexer import BM25Indexer
        from src.libs.embedding.embedding_factory import EmbeddingFactory
        from src.libs.vector_store.vector_store_factory import VectorStoreFactory

        validate_manifest(manifest, records)
        receipt_path, bm25_dir = collection_paths(collection)
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        if receipt.get("status") != "ready" or receipt["manifest"] != manifest or receipt["index_identity"] != index_identity(settings):
            raise ValueError("collection_not_ready_or_identity_mismatch")
        self.records = {r["chunk_id"]: r for r in records}
        store = VectorStoreFactory.create(settings, collection_name=collection)
        encoder = EmbeddingFactory.create(settings)
        indexer = BM25Indexer(index_dir=str(bm25_dir))
        dense = create_dense_retriever(settings=settings, embedding_client=encoder, vector_store=store)
        sparse = create_sparse_retriever(settings=settings, bm25_indexer=indexer, vector_store=store)
        sparse.default_collection = collection
        self.engine = create_hybrid_search(settings=settings, query_processor=QueryProcessor(),
                                          dense_retriever=dense, sparse_retriever=sparse)

    def search(self, query: str, limit: int = 10) -> list[dict]:
        if not isinstance(query, str) or not query.strip() or len(query) > 4000:
            raise ValueError("invalid_query")
        if type(limit) is not int or not 1 <= limit <= 20:
            raise ValueError("invalid_limit")
        details = self.engine.search(query, top_k=limit, return_details=True)
        if details.used_fallback or details.dense_error or details.sparse_error:
            raise RuntimeError("hybrid_retrieval_degraded")
        result = []
        for hit in details.results:
            row = self.records.get(hit.chunk_id)
            if row is None or hit.text != row["text"] or json.loads(hit.metadata["_scat_record_json"]) != row:
                raise ValueError("retrieved_evidence_mismatch")
            result.append({**row, "score": hit.score})
        return result


def evaluate_dataset(settings, collection: str, manifest: dict, records: list[dict],
                     dataset: dict, labels: dict | None = None) -> dict:
    cases = validate_dataset(dataset, manifest, records, labels)
    retriever = PreparedRetriever(settings, collection, manifest, records)
    # Cold model loading and a neutral, unscored warmup are recorded separately.
    started = time.perf_counter()
    retriever.search("知识库检索接口验证", limit=10)
    warmup_ms = (time.perf_counter() - started) * 1000
    rows = []
    for case in cases:
        started = time.perf_counter()
        hits = retriever.search(case["question"], limit=10)
        elapsed = (time.perf_counter() - started) * 1000
        ids = [hit["chunk_id"] for hit in hits]
        rows.append({"case_id": case["case_id"], "question": case["question"],
                     "category": case.get("category"), "human_review": case.get("human_review"),
                     "ranked_chunk_ids": ids, "ranked_scores": [h["score"] for h in hits],
                     "elapsed_ms": elapsed, **score_groups(case["document_claim_groups"], ids)})
        print(f"Evaluated {len(rows)}/{len(cases)}: {case['case_id']}", flush=True)
    metrics = {key: statistics.fmean(r[key] for r in rows) for key in
               ("group_recall_at_5", "group_recall_at_10", "complete_at_5", "complete_at_10",
                "any_at_5", "any_at_10", "first_group_reciprocal_rank")}
    latencies = sorted(r["elapsed_ms"] for r in rows)
    metrics.update(p50_ms=statistics.median(latencies),
                   p95_ms=latencies[__import__('math').ceil(.95 * len(latencies)) - 1])
    return {"schema_version": "scat-retrieval-evaluation/1.0", "dataset_version": dataset.get("dataset_version"),
            "dataset_scope": dataset.get("scope", dataset.get("status")), "case_count": len(rows),
            "collection": collection, "corpus_manifest": manifest, "index_identity": index_identity(settings),
            "retrieval_config": dataclasses.asdict(settings.retrieval), "rerank_applied": False,
            "scoring": "AND across groups; OR across alternatives; AND within each alternative",
            "warmup_ms": warmup_ms, "metrics": metrics, "cases": rows,
            "answer_generation": False, "paid_model_calls": 0,
            "limitations": ["Historical diagnostic set; not an untouched holdout",
                            "Evidence retrieval metrics; not answer accuracy or expert acceptance",
                            "Original review status and labels retained; no tuning in this run"]}
