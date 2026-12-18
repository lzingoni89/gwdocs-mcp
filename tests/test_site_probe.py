"""The spike's command line, loaded without Playwright: `--survey` and `--inspect` exclude each other."""

import importlib.util
import sys
import types
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "spike" / "site_probe.py"


@pytest.fixture
def probe(monkeypatch):
    package = types.ModuleType("playwright")
    sync_api = types.ModuleType("playwright.sync_api")
    sync_api.Error = type("Error", (Exception,), {})
    sync_api.TimeoutError = type("TimeoutError", (Exception,), {})
    sync_api.sync_playwright = lambda: pytest.fail("the parser must not start Playwright")
    package.sync_api = sync_api
    monkeypatch.setitem(sys.modules, "playwright", package)
    monkeypatch.setitem(sys.modules, "playwright.sync_api", sync_api)
    spec = importlib.util.spec_from_file_location("site_probe_under_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_survey_with_inspect_is_a_usage_error(probe, capsys):
    with pytest.raises(SystemExit) as exit_info:
        probe.build_parser().parse_args(["--survey", "--inspect", "x"])
    assert exit_info.value.code == 2
    assert "not allowed with argument" in capsys.readouterr().err


def test_inspect_takes_any_number_of_ids_and_survey_stands_alone(probe):
    parser = probe.build_parser()
    assert parser.parse_args(["--inspect"]).inspect == []
    assert parser.parse_args(["--inspect", "a", "b"]).inspect == ["a", "b"]
    survey = parser.parse_args(["--survey"])
    assert survey.survey is True and survey.inspect == []
