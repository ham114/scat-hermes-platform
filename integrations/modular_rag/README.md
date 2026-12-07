# Modular RAG integration

Upstream: https://github.com/jerry-ai-dev/MODULAR-RAG-MCP-SERVER

Pinned upstream commit: `f658c5a4011c8b826707a65a3b11ce9301b0626f`.

`overlay/` contains SCAT-authored prepared-chunk import, evaluation and local CPU
BGE provider extensions. It preserves frozen Docling text, chunk IDs, hashes and
locators. Install it with `scripts/install_modular_rag_overlay.py` into the pinned
sibling checkout. The upstream project and model weights are not vendored here.

The production GPU adapter is `src/modular_rag_gateway/original_models.py`.
It uses upstream ChromaStore and BM25Indexer, the original BGE-M3 and Qwen3
Reranker 0.6B weights, and SCAT candidate/rank fusion. Its sparse tokenizer and
IDF are upstream implementations, so results need not equal the old RAG.

Use `config/modular-rag-original-models.example.json` with the existing
`scat-rag-train` Anaconda environment. First run
`scripts/import_modular_rag_cache.py --config <config>`, then
`scripts/serve_modular_rag.py --config <config>`. Import uses a new immutable
collection; startup checks corpus, models, adapter code, sparse index and complete
evidence round-trip. A corpus or code change requires a new collection.

Serving stays on loopback port 18503. Set `SCAT_MODULAR_RAG_ENABLED=true`,
`SCAT_MODULAR_RAG_COLLECTION` and `SCAT_MODULAR_RAG_CORPUS_SHA256` in the platform,
actions and main Agent deployment together. The new skill tool is
`search_scat_modular_knowledge`; the original `search_scat_knowledge` API remains.
No paid model is invoked by the bridge. The Agent's existing answer-generation
model remains configured separately.

The old 149-chunk CPU profile remains available in
`config/modular-rag-bridge.example.json` for rollback and historical LIVE40 tests.
The new profile indexes the frozen aviation-v7 corpus (8,919 chunks). Do not
compare metrics across these two different corpus pins as a controlled A/B test.
