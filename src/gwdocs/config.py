"""Runtime configuration resolved from environment variables."""

import os
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def library_dir() -> Path:
    """Directory holding ingested documents (markdown, images, manifests) and the index."""
    return Path(os.environ.get("GWDOCS_HOME", PROJECT_ROOT / "library")).resolve()


def index_path() -> Path:
    """SQLite search index; a rebuildable artifact stored next to the library by default."""
    override = os.environ.get("GWDOCS_INDEX")
    return Path(override).resolve() if override else library_dir() / "index.sqlite"


def embed_model() -> str:
    """Sentence-transformers model used for chunk and query embeddings."""
    return os.environ.get("GWDOCS_EMBED_MODEL", "BAAI/bge-base-en-v1.5")
