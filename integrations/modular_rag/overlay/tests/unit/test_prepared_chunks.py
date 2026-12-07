import copy
import dataclasses
import json
from types import SimpleNamespace

import pytest

from src.core.settings import load_settings
from src.ingestion import prepared_chunks as adapter
from src.observability.evaluation.scat_adapter import (
    evidence_groups,
    score_groups,
    validate_dataset,
)


def row(cid="a", text="SCAT flight reference evidence"):
    return {"chunk_id": cid, "source_id": "manual", "source_version": "v1", "text": text,
            "text_sha256": adapter.digest(text.encode()), "section_path": ["A", "B"],
            "locator": {"kind": "docling", "refs": ["#/texts/1"], "page": 2}}


def corpus(tmp_path, rows=None):
    path = tmp_path / "corpus.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in (rows or [row()])) + "\n", encoding="utf-8")
    return adapter.load_prepared_corpus(path, adapter.digest(path.read_bytes()))


def test_corpus_hash_checked(tmp_path):
    path = tmp_path / "bad.jsonl"
    path.write_text(json.dumps(row()))
    with pytest.raises(ValueError, match="corpus_hash_mismatch"):
        adapter.load_prepared_corpus(path, "0" * 64)


@pytest.mark.parametrize("mutation,error", [
    (lambda r: r.update(text="changed"), "text_hash_mismatch"),
    (lambda r: r.pop("locator"), "missing_locator"),
    (lambda r: r.update(section_path="flattened"), "invalid_section_path"),
    (lambda r: r.update(source_version=""), "invalid_chunk_field"),
])
def test_invalid_evidence_rejected(mutation, error):
    record = row()
    mutation(record)
    with pytest.raises(ValueError, match=error):
        adapter.validate_records([record])


def test_duplicate_ids_rejected():
    with pytest.raises(ValueError, match="duplicate_chunk_id"):
        adapter.validate_records([row(), row()])


def test_manifest_detects_changed_metadata(tmp_path):
    manifest, records = corpus(tmp_path)
    records[0]["locator"]["page"] = 3
    with pytest.raises(ValueError, match="manifest_mismatch"):
        adapter.validate_manifest(manifest, records)


@pytest.mark.parametrize("name", ["../outside", "a/b", "a", "bad.name"])
def test_collection_paths_reject_escape(name):
    with pytest.raises(ValueError, match="invalid_collection_name"):
        adapter.collection_paths(name)


def test_group_score_requires_complete_alternative():
    groups = [{"alternatives": [["a", "b"], ["c"]]}, {"alternatives": [["d"]]}]
    incomplete = score_groups(groups, ["a", "d"])
    assert incomplete["group_recall_at_5"] == .5
    assert not incomplete["complete_at_5"]
    complete = score_groups(groups, ["a", "b", "d"])
    assert complete["complete_at_5"]
    assert complete["group_completion_ranks"] == [2, 3]
    assert score_groups(groups, ["c", "d"])["complete_at_5"]


def test_live_groups_remain_and_not_any():
    groups = evidence_groups({"evidence_groups": [["a", "b"], ["c"]]})
    assert not score_groups(groups, ["a", "c"])["complete_at_10"]


def test_duplicate_rankings_rejected():
    with pytest.raises(ValueError, match="duplicate_ranked_ids"):
        score_groups([{"alternatives": [["a"]]}], ["a", "a"])


def test_dataset_rejects_wrong_corpus_or_unknown_ids(tmp_path):
    manifest, records = corpus(tmp_path)
    dataset = {"corpus_sha256": "0" * 64, "cases": [
        {"case_id": "q", "question": "Question", "evidence_groups": [["a"]]}]}
    with pytest.raises(ValueError, match="dataset_corpus_hash_mismatch"):
        validate_dataset(dataset, manifest, records)
    dataset["corpus_sha256"] = manifest["corpus_sha256"]
    dataset["cases"][0]["evidence_groups"] = [["unknown"]]
    with pytest.raises(ValueError, match="unknown_evidence_chunk"):
        validate_dataset(dataset, manifest, records)


def test_quote_offsets_and_review_status_preserved(tmp_path):
    manifest, records = corpus(tmp_path)
    reference = {**{k: records[0][k] for k in ("chunk_id", "source_id", "source_version", "text_sha256")},
                 "quote": "SCAT", "start_char": 0, "end_char": 4}
    dataset = {"corpus_sha256": manifest["corpus_sha256"], "cases": [
        {"qid": "q", "question": "Question", "human_review": "pending", "claims": [
            {"text": "Claim", "evidence": [reference]}]}]}
    assert validate_dataset(dataset, manifest, records)[0]["human_review"] == "pending"
    reference["end_char"] = 5
    with pytest.raises(ValueError, match="evidence_quote_mismatch"):
        validate_dataset(dataset, manifest, records)


@pytest.fixture
def local_importer(tmp_path, monkeypatch):
    from src.libs.embedding import local_bge_embedding
    from src.libs.embedding.embedding_factory import EmbeddingFactory
    from src.libs.vector_store.chroma_store import ChromaStore
    from src.libs.vector_store.vector_store_factory import VectorStoreFactory
    settings = load_settings()
    settings = dataclasses.replace(settings,
        embedding=dataclasses.replace(settings.embedding, dimensions=3),
        vector_store=dataclasses.replace(settings.vector_store, persist_directory=str(tmp_path / "chroma")))
    original_resolve = adapter.resolve_path
    monkeypatch.setattr(adapter, "resolve_path", lambda p: tmp_path / p if str(p).startswith("data/") else original_resolve(p))
    stores = {}
    def create_store(settings, collection_name):
        stores.setdefault(collection_name, ChromaStore(settings, collection_name=collection_name))
        return stores[collection_name]
    monkeypatch.setattr(VectorStoreFactory, "create", create_store)
    monkeypatch.setattr(EmbeddingFactory, "create", lambda settings: SimpleNamespace(embed=lambda texts: [[1., 0., 0.] for _ in texts]))
    monkeypatch.setattr(local_bge_embedding, "_load_model", lambda path: SimpleNamespace(
        tokenizer=lambda texts, **kwargs: {"length": [len(t) for t in texts]}, max_seq_length=2048))
    return adapter.PreparedChunkImporter(settings), stores


def test_real_indexes_preserve_ids_provenance_and_repeat_import(tmp_path, local_importer):
    importer, stores = local_importer
    manifest, records = corpus(tmp_path, [row("a"), row("b", "Other aviation field evidence")])
    result = importer.ingest_chunks(manifest, records, "test-corpus")
    assert result["status"] == "ready" and not result["skipped"]
    stored = stores["test-corpus"].get_by_ids(["a", "b"])
    assert [r["id"] for r in stored] == ["a", "b"]
    assert json.loads(stored[0]["metadata"]["_scat_record_json"]) == records[0]
    assert importer.ingest_chunks(manifest, records, "test-corpus")["skipped"]
    changed = copy.deepcopy(records)
    changed[0]["source_version"] = "v2"
    changed_manifest = {**manifest, "records_sha256": adapter.digest(adapter.canonical(changed).encode())}
    with pytest.raises(ValueError, match="immutable_collection_identity_mismatch"):
        importer.ingest_chunks(changed_manifest, changed, "test-corpus")


def test_repeat_import_detects_missing_vector(tmp_path, local_importer):
    importer, stores = local_importer
    manifest, records = corpus(tmp_path)
    importer.ingest_chunks(manifest, records, "test-corrupt")
    stores["test-corrupt"].collection.delete(ids=["a"])
    with pytest.raises(ValueError, match="vector_count_mismatch"):
        importer.ingest_chunks(manifest, records, "test-corrupt")


def test_token_budget_rejected_before_store_creation(tmp_path, local_importer):
    importer, stores = local_importer
    manifest, records = corpus(tmp_path, [row(text="a" * 3000)])
    with pytest.raises(ValueError, match="chunk_exceeds_embedding_token_budget"):
        importer.ingest_chunks(manifest, records, "test-too-long")
    assert not stores
