"""Read-only loopback bridge. Run with the modular-rag Anaconda Python."""

from __future__ import annotations

import json
import logging
import math
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

logger = logging.getLogger(__name__)


def load_engine(config: dict):
    """Load only an existing ready snapshot; never ingest or change a collection."""
    root = Path(config["rag_project_root"]).resolve(strict=True)
    if not (root / "deployment/source.json").is_file():
        raise ValueError("Missing deployed modular RAG identity")
    sys.path.insert(0, str(root))
    if config.get("model_profile"):
        from modular_rag_gateway.original_models import OriginalModelRetriever

        engine = OriginalModelRetriever(config)
        return engine, len(engine.records)
    from src.core.settings import load_settings
    from src.ingestion.prepared_chunks import (
        collection_paths,
        load_prepared_corpus,
        verify_indexes,
    )
    from src.ingestion.storage.bm25_indexer import BM25Indexer
    from src.libs.vector_store.vector_store_factory import VectorStoreFactory
    from src.observability.evaluation.scat_adapter import PreparedRetriever

    corpus = (root / config["corpus"]).resolve(strict=True)
    settings_path = (root / config["settings"]).resolve(strict=True)
    if not corpus.is_relative_to(root) or not settings_path.is_relative_to(root):
        raise ValueError("Modular RAG inputs must be within its project")
    settings = load_settings(settings_path)
    if settings.embedding.provider != "local_bge":
        raise ValueError("Only the local embedding backend is enabled")
    manifest, records = load_prepared_corpus(corpus, config["corpus_sha256"])
    collection = config["collection"]
    receipt, bm25_dir = collection_paths(collection)
    if not receipt.is_file():
        raise ValueError("Ready collection receipt is missing")
    engine = PreparedRetriever(settings, collection, manifest, records)
    store = VectorStoreFactory.create(settings, collection_name=collection)
    verify_indexes(store, BM25Indexer(index_dir=str(bm25_dir)), collection, records)
    return engine, len(records)


def create_server(engine, *, collection: str, corpus_sha256: str, chunk_count: int,
                  host: str = "127.0.0.1", port: int = 18503):
    if host != "127.0.0.1" or type(port) is not int or not 0 <= port <= 65535:
        raise ValueError("Bridge must listen on IPv4 loopback")
    slots = threading.BoundedSemaphore(2)
    identity = {"backend": "modular_rag", "collection": collection, "corpus_sha256": corpus_sha256}

    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            super().setup()
            self.connection.settimeout(15)

        def send_json(self, code, value):
            raw = json.dumps(value, ensure_ascii=False, allow_nan=False).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            if self.path != "/health":
                self.send_json(404, {"status": "not_found"})
                return
            self.send_json(200, {"schema_version": "modular-rag-health/1", "status": "ready",
                                 **identity, "chunk_count": chunk_count})

        def do_POST(self):
            if self.path != "/search":
                self.send_json(404, {"status": "not_found"})
                return
            if not slots.acquire(blocking=False):
                self.send_json(429, {"status": "busy"})
                return
            try:
                self.search()
            finally:
                slots.release()

        def search(self):
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if self.headers.get("Transfer-Encoding") or not 0 < length <= 8192:
                    raise ValueError("Invalid body length")
                if self.headers.get_content_type() != "application/json":
                    raise ValueError("JSON required")
                raw = self.rfile.read(length)
                body = json.loads(raw)
                if not isinstance(body, dict) or set(body) - {"query", "limit"}:
                    raise ValueError("Unknown request fields")
                query, limit = body.get("query"), body.get("limit", 5)
                if not isinstance(query, str) or not 1 <= len(query.strip()) <= 1000:
                    raise ValueError("Invalid query")
                if type(limit) is not int or not 1 <= limit <= 10:
                    raise ValueError("Invalid limit")
            except (ValueError, TypeError, TimeoutError):
                self.send_json(400, {"status": "invalid_request"})
                return
            try:
                results = engine.search(query.strip(), limit=limit)
                ids = [row["chunk_id"] for row in results]
                if len(results) > limit or len(set(ids)) != len(ids) or any(
                    not math.isfinite(row["score"]) for row in results
                ):
                    raise ValueError("Invalid retrieval output")
                self.send_json(200, {"schema_version": "modular-rag-search/1", **identity,
                                     "results": results})
            except Exception as exc:  # Backend internals must not enter the HTTP response.
                logger.warning("modular_bridge_failed error_type=%s", type(exc).__name__)
                self.send_json(503, {"status": "retrieval_unavailable"})

        def log_message(self, *_):
            # Query content and source paths are not request logs.
            pass

    server = ThreadingHTTPServer((host, port), Handler)
    server.daemon_threads = True
    return server
