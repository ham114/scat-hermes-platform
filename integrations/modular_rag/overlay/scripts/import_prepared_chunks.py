"""Import an entire frozen SCAT/Docling chunk JSONL into an immutable collection."""
import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", ANONYMIZED_TELEMETRY="False", TOKENIZERS_PARALLELISM="false")
from src.core.settings import load_settings
from src.ingestion.prepared_chunks import PreparedChunkImporter, atomic_json, load_prepared_corpus


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus", required=True)
    parser.add_argument("--corpus-sha256", required=True)
    parser.add_argument("--collection", required=True)
    parser.add_argument("--config")
    parser.add_argument("--report", required=True)
    args = parser.parse_args()
    manifest, records = load_prepared_corpus(args.corpus, args.corpus_sha256)
    report = PreparedChunkImporter(load_settings(args.config)).ingest_chunks(manifest, records, args.collection)
    atomic_json(Path(args.report), report)
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
