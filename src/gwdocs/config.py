"""Runtime configuration resolved from environment variables."""
import os
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def library_dir() -> Path:
    """Directory holding ingested documents (markdown, images, manifests) and the index."""
    return Path(os.environ.get("GWDOCS_HOME", PROJECT_ROOT / "library")).resolve()
