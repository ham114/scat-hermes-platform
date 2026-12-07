"""Serve a ready modular RAG collection using its existing Anaconda environment."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from modular_rag_gateway.server import create_server, load_engine  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True)
    args = parser.parse_args()
    if not (Path(sys.prefix) / "conda-meta").is_dir():
        raise ValueError("Use the existing modular-rag Anaconda environment")
    os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1",
                      ANONYMIZED_TELEMETRY="False", TOKENIZERS_PARALLELISM="false",
                      OMP_NUM_THREADS="4")
    config = json.loads(Path(args.config).read_text(encoding="utf-8"))
    engine, count = load_engine(config)
    server = create_server(engine, collection=config["collection"],
                           corpus_sha256=config["corpus_sha256"], chunk_count=count,
                           host=config.get("host", "127.0.0.1"), port=config.get("port", 18503))
    print(json.dumps({"status": "ready", "port": server.server_port}), flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
