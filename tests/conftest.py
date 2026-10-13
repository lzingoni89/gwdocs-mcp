import os
from pathlib import Path

import pytest


@pytest.fixture(scope="session")
def sample_pdf() -> Path:
    """Licensed sample PDF; never committed. Tests using it skip when it is unavailable."""
    path = os.environ.get("GWDOCS_SAMPLE_PDF")
    if not path or not Path(path).is_file():
        pytest.skip("GWDOCS_SAMPLE_PDF not set or missing")
    return Path(path)
