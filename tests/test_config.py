from pathlib import Path

from gwdocs.config import PROJECT_ROOT, library_dir


def test_library_dir_defaults_to_project_library(monkeypatch):
    monkeypatch.delenv("GWDOCS_HOME", raising=False)
    assert library_dir() == PROJECT_ROOT / "library"


def test_library_dir_honors_env(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("GWDOCS_HOME", str(tmp_path))
    assert library_dir() == tmp_path.resolve()
