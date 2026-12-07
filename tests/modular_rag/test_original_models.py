"""Regression checks for upstream index compatibility and reranking bounds."""
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from modular_rag_gateway.original_models import OriginalModelRetriever, build_sparse_index


@pytest.mark.parametrize("query,limit", [("", 5), ("x" * 1001, 5), (None, 5), ("x", True), ("x", 11)])
def test_invalid_request_is_rejected_before_model_or_store(query, limit):
    engine = object.__new__(OriginalModelRetriever)
    with pytest.raises(ValueError):
        engine.search(query, limit)


def test_sparse_builder_matches_real_upstream_format_and_query(tmp_path):
    # Upstream is a separately deployed checkout; run this test there as well.
    source = Path(__file__).resolve().parents[2].parent / "MODULAR-RAG-MCP-SERVER/src/ingestion/storage/bm25_indexer.py"
    if not source.is_file():
        pytest.skip("requires pinned sibling modular RAG checkout")
    spec = importlib.util.spec_from_file_location("upstream_bm25_parity", source)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    stats = [{"chunk_id": "a", "term_frequencies": {"scat": 2, "altitude": 1}, "doc_length": 3},
             {"chunk_id": "b", "term_frequencies": {"scat": 1}, "doc_length": 1},
             {"chunk_id": "c", "term_frequencies": {"other": 1}, "doc_length": 1}]
    a = module.BM25Indexer(str(tmp_path / "original"), k1=.8, b=.3)
    b = module.BM25Indexer(str(tmp_path / "linear"), k1=.8, b=.3)
    a.build(stats, "parity")
    build_sparse_index(b, stats, "parity")
    assert json.loads(a._get_index_path("parity").read_text()) == json.loads(b._get_index_path("parity").read_text())
    assert a.query(["scat", "altitude"]) == b.query(["scat", "altitude"])


def test_sparse_builder_rejects_empty_documents():
    indexer = SimpleNamespace(_validate_term_stats=lambda _: None)
    with pytest.raises(ValueError, match="empty_sparse_document"):
        build_sparse_index(indexer, [{"chunk_id": "a", "term_frequencies": {}, "doc_length": 0}], "x")
