"""The environment the suite runs in matches `uv.lock` for the packages whose version changes behaviour
(extraction, embeddings, XML validation, the toolchain), so a stale virtual environment fails loudly instead of
validating an older dependency set. Run `uv sync --extra dev` when this fails."""

import tomllib
from importlib.metadata import version
from pathlib import Path

import pytest

LOCKFILE = Path(__file__).resolve().parents[1] / "uv.lock"
PINNED = ["torch", "transformers", "docling", "lxml", "numpy", "pydantic", "pytest", "ruff", "pymupdf"]


def locked_versions() -> dict[str, str]:
    packages = tomllib.loads(LOCKFILE.read_text(encoding="utf-8"))["package"]
    return {package["name"]: package["version"] for package in packages if "version" in package}


@pytest.mark.parametrize("name", PINNED)
def test_installed_version_matches_the_lock(name):
    assert version(name) == locked_versions()[name]


def test_pymupdf_stays_below_2():
    assert int(locked_versions()["pymupdf"].split(".")[0]) < 2
