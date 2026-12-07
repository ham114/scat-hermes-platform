"""Import pinned SCAT vectors into a separate modular RAG snapshot (Anaconda)."""
import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True)
    args = parser.parse_args()
    if not (Path(sys.prefix) / "conda-meta").is_dir():
        raise ValueError("Anaconda environment required")
    os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1",
                      ANONYMIZED_TELEMETRY="False", TOKENIZERS_PARALLELISM="false",
                      OMP_NUM_THREADS="4")
    config = json.loads(Path(args.config).read_text())
    sys.path.insert(0, str(Path(config["rag_project_root"]).resolve(strict=True)))
    from modular_rag_gateway.original_models import import_cached_corpus

    receipt = import_cached_corpus(config)
    print(json.dumps({"status": receipt["status"], "collection": receipt["collection"],
                      "chunk_count": receipt["manifest"]["chunk_count"]}))


if __name__ == "__main__":
    main()
