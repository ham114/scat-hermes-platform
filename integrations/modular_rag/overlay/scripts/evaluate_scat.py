"""Run deterministic evidence-group retrieval evaluation; no LLM calls."""
import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", ANONYMIZED_TELEMETRY="False", TOKENIZERS_PARALLELISM="false")
from src.core.settings import load_settings
from src.ingestion.prepared_chunks import atomic_json, digest, load_prepared_corpus
from src.observability.evaluation.scat_adapter import evaluate_dataset


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus", required=True)
    parser.add_argument("--corpus-sha256", required=True)
    parser.add_argument("--dataset", required=True)
    parser.add_argument("--dataset-sha256", required=True)
    parser.add_argument("--claim-groups")
    parser.add_argument("--claim-groups-sha256")
    parser.add_argument("--collection", required=True)
    parser.add_argument("--config")
    parser.add_argument("--report", required=True)
    args = parser.parse_args()
    manifest, records = load_prepared_corpus(args.corpus, args.corpus_sha256)
    raw = Path(args.dataset).read_bytes()
    if digest(raw) != args.dataset_sha256:
        raise ValueError("dataset_file_hash_mismatch")
    labels = None
    if args.claim_groups:
        extra = Path(args.claim_groups).read_bytes()
        if digest(extra) != args.claim_groups_sha256:
            raise ValueError("claim_group_file_hash_mismatch")
        labels = json.loads(extra)
    report = evaluate_dataset(load_settings(args.config), args.collection, manifest, records, json.loads(raw), labels)
    report["dataset_file_sha256"] = args.dataset_sha256
    report["claim_groups_file_sha256"] = args.claim_groups_sha256
    atomic_json(Path(args.report), report)
    print(json.dumps({"case_count": report["case_count"], "metrics": report["metrics"]}, indent=2))


if __name__ == "__main__":
    main()
