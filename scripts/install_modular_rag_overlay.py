"""Install SCAT's prepared-chunk overlay into the pinned modular RAG checkout."""
import argparse
import json
import shutil
from pathlib import Path

REVISION = "f658c5a4011c8b826707a65a3b11ce9301b0626f"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rag-project-root", type=Path, required=True)
    args = parser.parse_args()
    root = args.rag_project_root.resolve(strict=True)
    identity = json.loads((root / "deployment/source.json").read_text())
    # Deployments obtained through the API retain the source commit as metadata.
    if REVISION not in json.dumps(identity):
        raise ValueError("modular_rag_revision_mismatch")
    overlay = Path(__file__).resolve().parents[1] / "integrations/modular_rag/overlay"
    for source in overlay.rglob("*.py"):
        target = root / source.relative_to(overlay)
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists() and target.read_bytes() != source.read_bytes():
            raise ValueError("existing_overlay_differs:" + str(target.relative_to(root)))
        shutil.copy2(source, target)
    factory = root / "src/libs/embedding/embedding_factory.py"
    text = factory.read_text()
    if 'register_provider("local_bge", LocalBGEEmbedding)' not in text:
        factory.write_text(text + '\nfrom src.libs.embedding.local_bge_embedding import LocalBGEEmbedding\n'
                           + 'EmbeddingFactory.register_provider("local_bge", LocalBGEEmbedding)\n')
    print("SCAT prepared-chunk overlay installed at pinned upstream " + REVISION)


if __name__ == "__main__":
    main()
