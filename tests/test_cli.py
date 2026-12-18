"""`gwdocs` command line over a temporary library and index, with a fake embedder and a fake converter."""

import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from test_index_store import FakeEmbedder, b, downgrade_to_format_1
from test_registry import make_version

from gwdocs import cli
from gwdocs.index import open_index
from gwdocs.registry import normalize_products, read_manifest

DOC = "billing-guide"


@pytest.fixture
def library(tmp_path, monkeypatch) -> Path:
    root = tmp_path / "library"
    monkeypatch.setenv("GWDOCS_HOME", str(root))
    monkeypatch.setenv("GWDOCS_INDEX", str(tmp_path / "index.sqlite"))
    embedder = FakeEmbedder()
    monkeypatch.setattr(cli, "make_embedder", lambda: embedder)
    return root


def fake_pdf(folder: Path, doc_id: str, release: str, extra: str = "") -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{doc_id}-{release}.pdf"
    path.write_text(f"%PDF-fake {doc_id} {release} {extra}", encoding="utf-8")
    return path


@pytest.fixture
def converter(monkeypatch) -> list[Path]:
    """Replace the Docling pipeline: a fake PDF `%PDF-fake <doc_id> <release>` becomes a 1-page version."""
    calls: list[Path] = []

    def ingest_pdf(pdf_path, out_root, pages=None, products=None):
        pdf_path = Path(pdf_path)
        calls.append(pdf_path)
        data = pdf_path.read_bytes()
        if b"broken" in data:
            raise RuntimeError("cannot convert")
        _, doc_id, release, *_ = data.decode().split(" ")
        version_dir = Path(out_root) / doc_id / f"{release}_2026-01-01"
        previous = read_manifest(version_dir) if (version_dir / "manifest.json").is_file() else {}
        source = data
        version_dir.mkdir(parents=True, exist_ok=True)
        (version_dir / "source.pdf").write_bytes(source)
        path = ("Billing Guide",)
        blocks = [b("heading", "# Billing Guide", path, 1), b("paragraph", f"Invoices are grouped into billing plans {release}.", path, 1)]
        for i, block in enumerate(blocks):
            block["id"] = f"p1-{i}"
        manifest = {
            "doc_id": doc_id,
            "version_id": version_dir.name,
            "release": release,
            "revision": "2026-01-01",
            "document_name": "Billing Guide",
            "title": "Billing Guide",
            "source_sha256": hashlib.sha256(source).hexdigest(),
            "page_count": 1,
            "pages_converted": pages or [1],
            "toc": [],
            "pipeline_version": cli.pipeline_version(),
            "products": normalize_products(previous.get("products") if products is None else products),
            "counts": {"blocks": len(blocks), "images_kept": 0},
            "ingested_at": "2026-10-13T00:00:00+00:00",
        }
        (version_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        (version_dir / "blocks.jsonl").write_text("".join(json.dumps(x) + "\n" for x in blocks), encoding="utf-8")
        return version_dir

    monkeypatch.setattr(cli, "ingest_pdf", ingest_pdf)
    return calls


def run(capsys, *argv) -> tuple[int, str, str]:
    code = cli.main(list(argv))
    out, err = capsys.readouterr()
    return code, out, err


def listed(capsys) -> dict[str, dict]:
    code, out, _ = run(capsys, "list", "--json")
    assert code == 0
    return {d["version_key"]: d for d in json.loads(out)}


# --- ingest --------------------------------------------------------------------------------------


def test_ingest_folder_indexes_each_pdf_and_tags_products(library, converter, tmp_path, capsys):
    pdfs = tmp_path / "pdfs"
    fake_pdf(pdfs, DOC, "2024.11")
    fake_pdf(pdfs, DOC, "2025.03")
    fake_pdf(pdfs / "nested", "other-doc", "2024.11")
    code, out, _ = run(capsys, "ingest", str(pdfs), "--product", "policy center")
    assert code == 0
    assert f"{DOC}/2024.11_2026-01-01  indexed  blocks=2 images=0" in out
    assert f"{DOC}/2025.03_2026-01-01  indexed" in out and "other-doc" not in out  # not recursive
    docs = listed(capsys)
    assert {k: d["status"] for k, d in docs.items()} == {f"{DOC}/2025.03_2026-01-01": "current", f"{DOC}/2024.11_2026-01-01": "superseded"}
    assert docs[f"{DOC}/2025.03_2026-01-01"]["products"] == ["PolicyCenter"]

    code, out, _ = run(capsys, "ingest", str(pdfs), "--recursive")
    assert code == 0 and "other-doc/2024.11_2026-01-01  indexed" in out


def test_ingest_skips_unchanged_pdf_before_conversion(library, converter, tmp_path, capsys):
    pdf = fake_pdf(tmp_path, DOC, "2024.11")
    assert run(capsys, "ingest", str(pdf))[0] == 0
    assert len(converter) == 1

    code, out, _ = run(capsys, "ingest", str(pdf), "--product", "AppEvents")
    assert code == 0 and f"{DOC}/2024.11_2026-01-01  unchanged" in out
    assert len(converter) == 1
    assert listed(capsys)[f"{DOC}/2024.11_2026-01-01"]["products"] == ["AppEvents"]

    # A different page selection or --force converts again.
    code, out, _ = run(capsys, "ingest", str(pdf), "--pages", "1", "--force")
    assert code == 0 and "reindexed" in out and len(converter) == 2


def test_ingest_converts_again_when_the_pipeline_version_changed(library, converter, tmp_path, capsys, monkeypatch):
    pdf = fake_pdf(tmp_path, DOC, "2024.11")
    run(capsys, "ingest", str(pdf))
    monkeypatch.setattr(cli, "pipeline_version", lambda: "999")
    code, out, _ = run(capsys, "ingest", str(pdf))
    assert code == 0 and len(converter) == 2


def test_ingest_continues_after_a_failing_pdf_and_exits_non_zero(library, converter, tmp_path, capsys):
    broken = fake_pdf(tmp_path, "broken-doc", "2024.11", "broken")
    good = fake_pdf(tmp_path, DOC, "2024.11")
    code, out, err = run(capsys, "ingest", str(broken), str(tmp_path / "missing.pdf"), str(good))
    assert code == 1
    assert "RuntimeError: cannot convert" in err and "missing.pdf: not found" in err and "2 failed" in err
    assert f"{DOC}/2024.11_2026-01-01  indexed" in out
    assert list(listed(capsys)) == [f"{DOC}/2024.11_2026-01-01"]


def test_ingest_no_index_only_converts(library, converter, tmp_path, capsys):
    code, out, _ = run(capsys, "ingest", str(fake_pdf(tmp_path, DOC, "2024.11")), "--no-index")
    assert code == 0 and f"{DOC}/2024.11_2026-01-01  ingested" in out
    assert (library / DOC / "2024.11_2026-01-01" / "manifest.json").is_file()
    assert listed(capsys) == {}


def product_map(library: Path) -> dict:
    return json.loads((library / "products.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("no_index", [False, True])
def test_ingest_tags_a_new_version_of_a_mapped_doc(library, converter, tmp_path, capsys, no_index):
    assert run(capsys, "ingest", str(fake_pdf(tmp_path, DOC, "2024.11")), "--product", "policy center")[0] == 0
    assert product_map(library) == {DOC: ["PolicyCenter"]}
    code, out, _ = run(capsys, "ingest", str(fake_pdf(tmp_path, DOC, "2025.03")), *(["--no-index"] if no_index else []))
    assert code == 0 and f"{DOC}/2025.03_2026-01-01" in out
    assert read_manifest(library / DOC / "2025.03_2026-01-01")["products"] == ["PolicyCenter"]
    if no_index:
        run(capsys, "sync")
    assert listed(capsys)[f"{DOC}/2025.03_2026-01-01"]["products"] == ["PolicyCenter"]
    hits = json.loads(run(capsys, "search", "billing plans", "--product", "PolicyCenter", "--json")[1])
    assert hits and {h["release"] for h in hits} == {"2025.03"}


def test_ingest_with_an_invalid_product_map_fails_before_converting(library, converter, tmp_path, capsys):
    library.mkdir()
    (library / "products.json").write_text("{not json", encoding="utf-8")
    code, _, err = run(capsys, "ingest", str(fake_pdf(tmp_path, DOC, "2024.11")))
    assert code == 1 and "products.json" in err and converter == []


def test_library_option_overrides_gwdocs_home(library, converter, tmp_path, capsys, monkeypatch):
    monkeypatch.delenv("GWDOCS_INDEX")
    other = tmp_path / "other"
    pdf = fake_pdf(tmp_path, DOC, "2024.11")
    assert run(capsys, "--library", str(other), "ingest", str(pdf))[0] == 0
    assert (other / DOC / "2024.11_2026-01-01").is_dir() and (other / "index.sqlite").is_file()
    assert not library.exists()
    # The global option is also accepted after the command.
    assert run(capsys, "list", "--library", str(other))[1].count("2024.11") >= 1


@pytest.mark.sample_pdf
def test_ingest_real_pdf_pages_without_index(sample_pdf, library, capsys):
    code, out, _ = run(capsys, "ingest", str(sample_pdf), "--pages", "55", "--no-index")
    assert code == 0, out
    (version_dir,) = [p for p in library.glob("*/*") if (p / "manifest.json").is_file()]
    assert read_manifest(version_dir)["pages_converted"] == [55]
    assert f"{version_dir.parent.name}/{version_dir.name}  ingested" in out
    assert not (library / "index.sqlite").exists()


# --- index maintenance -----------------------------------------------------------------------------


def test_sync_reindex_and_rebuild_vectors(library, capsys, monkeypatch):
    make_version(library, "2024.11")
    make_version(library, "2025.03")
    code, out, _ = run(capsys, "sync")
    assert code == 0 and f"indexed  {DOC}/2025.03_2026-01-01" in out and "2 indexed" in out
    code, out, _ = run(capsys, "sync", "--json")
    assert code == 0 and len(json.loads(out)["unchanged"]) == 2
    code, out, _ = run(capsys, "reindex")
    assert code == 0 and "2 reindexed" in out

    monkeypatch.setattr(cli, "make_embedder", lambda: FakeEmbedder(model_id="fake-other", dim=32))
    assert run(capsys, "search", "billing plans")[0] == 1  # vectors were built with another model
    code, out, _ = run(capsys, "reindex", "--rebuild-vectors")
    assert code == 0 and "rebuilt vectors for 2 chunks" in out
    assert "billing plans" in run(capsys, "search", "billing plans")[1].lower()


def test_reindex_upgrades_an_old_format_index_and_keeps_the_embedding_cache(library, capsys):
    make_version(library, "2024.11")
    make_version(library, "2025.03")
    assert run(capsys, "sync")[0] == 0
    index_file = Path(os.environ["GWDOCS_INDEX"])
    conn = open_index(index_file)
    cache = {row[0] for row in conn.execute("SELECT key FROM embedding_cache")}
    downgrade_to_format_1(conn)
    conn.close()

    for argv in (("search", "billing plans"), ("sync",), ("reindex", "--rebuild-vectors")):
        code, _, err = run(capsys, *argv)
        assert code == 1 and "gwdocs reindex" in err, argv
    code, out, err = run(capsys, "reindex")
    assert code == 0 and "2 reindexed" in out and "format" in err
    assert "billing plans" in run(capsys, "search", "billing plans")[1].lower()
    conn = open_index(index_file)
    assert cache <= {row[0] for row in conn.execute("SELECT key FROM embedding_cache")}
    conn.close()


def test_list_prints_a_table(library, capsys):
    make_version(library, "2024.11", products=["PolicyCenter"])
    run(capsys, "sync")
    code, out, _ = run(capsys, "list")
    header, row = out.splitlines()
    assert header.split() == ["VERSION", "STATUS", "RELEASE", "REVISION", "PRODUCTS", "PIPELINE", "CHUNKS"]
    assert row.split() == [f"{DOC}/2024.11_2026-01-01", "current", "2024.11", "2026-01-01", "PolicyCenter", "1", "1"]


# --- reading -------------------------------------------------------------------------------------


def test_search_prints_ranked_hits_and_json(library, capsys):
    make_version(library, "2024.11", text="Invoices are grouped into billing plans. " + "Filler text. " * 40)
    make_version(library, "2025.03", products=["BillingCenter"])
    run(capsys, "sync")
    code, out, _ = run(capsys, "search", "billing plans")
    assert code == 0
    lines = out.splitlines()
    assert lines[0].startswith("1. [") and f"({DOC}/2025.03_2026-01-01)" in lines[0]
    assert "Billing Guide  p1  section_id=" in lines[1] and "Release 2025.03" in lines[2]

    code, out, _ = run(capsys, "search", "billing plans", "--all-versions", "--json", "--limit", "5")
    hits = json.loads(out)
    assert {h["release"] for h in hits} == {"2024.11", "2025.03"}
    assert {"section_id", "section_path", "page_start", "score", "text"} <= hits[0].keys()
    long_snippet = [line for line in run(capsys, "search", "billing", "--release", "2024.11", "--all-versions")[1].splitlines() if "Filler" in line]
    assert long_snippet and len(long_snippet[0].strip()) <= cli.SNIPPET_CHARS + 3 and long_snippet[0].endswith("...")

    assert json.loads(run(capsys, "search", "billing plans", "--product", "billing center", "--json")[1])
    assert run(capsys, "search", "billing plans", "--doc", "nope")[1].strip() == "no results"


@pytest.mark.parametrize("limit", ["0", "-1"])
def test_search_rejects_a_limit_below_1(library, capsys, monkeypatch, limit):
    monkeypatch.setattr(cli, "search", lambda *a, **k: pytest.fail("searched"))
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["search", "billing plans", "--limit", limit])
    out, err = capsys.readouterr()
    assert exit_info.value.code == 2
    assert out == ""
    assert "usage:" in err and f"--limit: expected a whole number of 1 or more, got {limit!r}" in err


def test_search_limit_1_returns_one_hit(library, capsys):
    make_version(library, "2024.11")
    make_version(library, "2025.03")
    run(capsys, "sync")
    code, out, _ = run(capsys, "search", "billing plans", "--all-versions", "--json", "--limit", "1")
    assert code == 0 and len(json.loads(out)) == 1


def test_section_and_page_print_markdown(library, capsys):
    make_version(library, "2024.11")
    run(capsys, "sync")
    (hit,) = json.loads(run(capsys, "search", "billing plans", "--json", "--limit", "1")[1])
    code, out, _ = run(capsys, "section", hit["section_id"], "--no-subsections")
    assert code == 0 and out.startswith("# Billing Guide") and "billing plans" in out
    code, out, _ = run(capsys, "page", f"{DOC}/2024.11_2026-01-01", "1")
    assert code == 0 and "<!-- section: Billing Guide -->" in out
    code, _, err = run(capsys, "section", "unknown")
    assert code == 1 and "error: unknown section" in err


def test_output_survives_a_legacy_console_encoding(library, capsys, monkeypatch):
    make_version(library, "2024.11", text="Check mark \u2713 and arrow \u2192")
    run(capsys, "sync")
    raw = io.BytesIO()
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(raw, encoding="cp1252"))
    assert cli.main(["page", f"{DOC}/2024.11_2026-01-01", "1"]) == 0
    sys.stdout.flush()
    assert "\u2713 and arrow \u2192" in raw.getvalue().decode("utf-8")


def test_check_reports_quality_by_key_or_directory(library, capsys):
    version = make_version(library, "2024.11")
    code, out, _ = run(capsys, "check", f"{DOC}/2024.11_2026-01-01")
    assert code == 0 and "blocks: 2" in out and "pages.without_blocks: []" in out
    code, out, _ = run(capsys, "check", str(version), "--json")
    assert code == 0 and json.loads(out)["by_kind"] == {"heading": 1, "paragraph": 1}
    code, _, err = run(capsys, "check", "../outside")
    assert code == 1 and err.startswith("error:")


def test_products_sets_tags_and_refreshes_the_index(library, capsys):
    version = make_version(library, "2024.11")
    code, out, _ = run(capsys, "products", f"{DOC}/2024.11_2026-01-01", "--set", "policy center", "Kafka")
    assert code == 0 and "not indexed yet" in out
    assert read_manifest(version)["products"] == ["PolicyCenter", "Kafka"]
    run(capsys, "sync")
    code, out, _ = run(capsys, "products", f"{DOC}/2024.11_2026-01-01", "--set", "AppEvents")
    assert code == 0 and "not indexed" not in out
    assert listed(capsys)[f"{DOC}/2024.11_2026-01-01"]["products"] == ["AppEvents"]


def test_products_records_the_map_and_retags_every_version_of_the_doc(library, converter, tmp_path, capsys):
    make_version(library, "2024.11")
    make_version(library, "2025.03")
    make_version(library, "2024.11", doc_id="other-doc", products=["ClaimCenter"])
    run(capsys, "sync")
    code, out, _ = run(capsys, "products", f"{DOC}/2024.11_2026-01-01", "--set", "integration gateway")
    assert code == 0 and "1 other version" in out
    assert product_map(library) == {DOC: ["IntegrationGateway"]}
    assert {k: d["products"] for k, d in listed(capsys).items()} == {
        f"{DOC}/2024.11_2026-01-01": ["IntegrationGateway"],
        f"{DOC}/2025.03_2026-01-01": ["IntegrationGateway"],
        "other-doc/2024.11_2026-01-01": ["ClaimCenter"],
    }
    # The next version of the document inherits the tags.
    assert run(capsys, "ingest", str(fake_pdf(tmp_path, DOC, "2026.01")))[0] == 0
    assert listed(capsys)[f"{DOC}/2026.01_2026-01-01"]["products"] == ["IntegrationGateway"]


def test_remove_requires_yes_to_delete_files(library, capsys):
    make_version(library, "2024.11")
    make_version(library, "2025.03")
    run(capsys, "sync")
    key = f"{DOC}/2025.03_2026-01-01"
    code, _, err = run(capsys, "remove", key, "--delete-files")
    assert code == 1 and "without --yes" in err
    assert (library / key).is_dir() and key in listed(capsys)

    code, out, _ = run(capsys, "remove", key, "--delete-files", "--yes")
    assert code == 0 and "removed from index, files deleted" in out
    assert not (library / key).exists()
    assert listed(capsys)[f"{DOC}/2024.11_2026-01-01"]["status"] == "current"

    code, out, _ = run(capsys, "remove", f"{DOC}/2024.11_2026-01-01")
    assert code == 0 and (library / DOC / "2024.11_2026-01-01").is_dir() and listed(capsys) == {}


def test_stale_and_reingest_stale(library, converter, tmp_path, capsys):
    pdf = fake_pdf(tmp_path, DOC, "2024.11")
    old = make_version(library, "2024.11", pipeline="0", sha=hashlib.sha256(pdf.read_bytes()).hexdigest())
    shutil.copyfile(pdf, old / "source.pdf")
    make_version(library, "2023.10", pipeline=None)
    make_version(library, "2025.03", pipeline=cli.pipeline_version())  # current pipeline: not stale

    code, out, _ = run(capsys, "stale")
    assert code == 0
    assert f"{DOC}/2024.11_2026-01-01  pipeline=0  source.pdf" in out
    assert f"{DOC}/2023.10_2026-01-01  pipeline=-  needs the original PDF" in out
    assert "2025.03" not in out

    code, out, _ = run(capsys, "reingest-stale")
    assert code == 0 and "dry run" in out and converter == []

    (library / "products.json").write_text(json.dumps({DOC: ["AppEvents"]}), encoding="utf-8")
    code, out, _ = run(capsys, "reingest-stale", "--yes")
    assert code == 0 and converter == [old / "source.pdf"]
    assert read_manifest(old)["products"] == ["AppEvents"]
    assert f"{DOC}/2024.11_2026-01-01  indexed" in out and "2023.10_2026-01-01  skipped: needs the original PDF" in out
    assert read_manifest(old)["pipeline_version"] == cli.pipeline_version()
    assert [item for item in run(capsys, "stale")[1].splitlines() if "2024.11" in item] == []


def test_an_index_that_is_not_a_database_is_an_error_not_a_traceback(library, capsys, tmp_path):
    (tmp_path / "index.sqlite").write_bytes(b"not a database " * 100)
    code, out, err = run(capsys, "list")
    assert code == 1
    assert out == ""
    assert err.startswith("error: ")


# --- startup ---------------------------------------------------------------------------------------


def test_pipeline_version_is_the_ingest_constant():
    from gwdocs.ingest import PIPELINE_VERSION

    assert cli.pipeline_version() == PIPELINE_VERSION


def test_light_commands_do_not_import_docling_or_torch(tmp_path):
    version = make_version(tmp_path / "library", "2024.11", pipeline="0")
    script = (
        "import sys\n"
        "from gwdocs.cli import main\n"
        f"for argv in (['list'], ['stale'], ['check', {str(version)!r}], ['page', 'x/y', '1']):\n"
        "    main(argv)\n"
        "heavy = [m for m in ('docling', 'torch', 'sentence_transformers') if m in sys.modules]\n"
        "assert not heavy, heavy\n"
        "print('ok')\n"
    )
    env = {**os.environ, "GWDOCS_HOME": str(tmp_path / "library"), "GWDOCS_INDEX": str(tmp_path / "index.sqlite")}
    result = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, env=env, timeout=120)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip().endswith("ok")
