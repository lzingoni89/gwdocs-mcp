"""Ingestion checks on probe pages of the licensed sample PDF (skipped when it is unavailable)."""

import json
import re
from pathlib import Path

import pytest

from gwdocs.ingest import ingest_pdf

pytestmark = pytest.mark.sample_pdf

# 53-54, 68-69 and 85-86 hold code listings split by a page break.
PROBE_PAGES = [13, 14, 37, 53, 54, 55, 68, 69, 85, 86, 167]
RUNNING_HEADER = "Guidewire Cloud Platform 2024.11 Integration Gateway Framework"


@pytest.fixture(scope="session")
def ingested(sample_pdf, tmp_path_factory) -> Path:
    return ingest_pdf(sample_pdf, tmp_path_factory.mktemp("library"), pages=PROBE_PAGES)


@pytest.fixture(scope="session")
def markdown(ingested) -> str:
    return (ingested / "document.md").read_text(encoding="utf-8")


@pytest.fixture(scope="session")
def blocks(ingested) -> list[dict]:
    lines = (ingested / "blocks.jsonl").read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines]


@pytest.fixture(scope="session")
def manifest(ingested) -> dict:
    return json.loads((ingested / "manifest.json").read_text(encoding="utf-8"))


def test_layout_uses_doc_and_version_ids(ingested, manifest):
    assert ingested.parent.name == "integration-gateway-framework"
    assert ingested.name == "2024.11_2026-09-25"
    assert manifest["release"] == "2024.11"
    assert manifest["revision"] == "2026-09-25"
    assert manifest["doc_id"] == "integration-gateway-framework"
    assert manifest["pages_converted"] == PROBE_PAGES
    assert re.fullmatch(r"[0-9a-f]{64}", manifest["source_sha256"])
    assert manifest["page_count"] == 348


def test_p55_table_keeps_multiline_cells_in_rows(markdown):
    lines = markdown.splitlines()
    assert any("allowOverwrite(" in l and "Enables or disables overwriting of previously generated code" in l for l in lines)
    assert any("specCopy(" in l and "Saves a local copy of the OpenAPI spec" in l for l in lines)


def test_p37_code_keeps_lines_and_indentation(markdown):
    fences = re.findall(r"^```[a-z]*\n(.*?)^```", markdown, re.S | re.M)
    code = next(f for f in fences if 'from("file:src/data?noop=true")' in f)
    lines = code.splitlines()
    i = next(n for n, l in enumerate(lines) if l.strip() == 'from("file:src/data?noop=true")')
    assert lines[i + 1].strip() == '.routeId("example route")'

    def indent(line):
        return len(line) - len(line.lstrip())

    configure = next(l for l in lines if "public void configure()" in l)
    assert indent(lines[i + 1]) > indent(configure)


def test_running_header_is_not_body_text(markdown):
    assert all(line.strip() != RUNNING_HEADER for line in markdown.splitlines())


def test_p167_blocks_have_app_events_section(blocks):
    p167 = [b for b in blocks if b["page"] == 167]
    assert p167
    assert all(any("app events" in s.casefold() for s in b["section_path"]) for b in p167)


def test_markdown_marks_pages_and_heading_depth(markdown, blocks):
    for page in PROBE_PAGES:
        assert f"<!-- page {page} -->" in markdown
    heading = next(b for b in blocks if b["kind"] == "heading")
    assert heading["text"].startswith("#" * min(len(heading["section_path"]), 6) + " ")


def test_real_images_kept_and_repeated_logo_dropped(ingested, blocks, manifest):
    files = sorted((ingested / "images").glob("*.png"))
    assert files
    image_blocks = [b for b in blocks if b["kind"] == "image"]
    assert len(image_blocks) == len(files) == manifest["counts"]["images_kept"]
    # The 474x76 logo sits in the top margin of every probe page.
    assert all(b["bbox"][1] > 60 for b in image_blocks)
    assert manifest["counts"]["images_dropped"]["decoration"] >= len(PROBE_PAGES)
    for b in image_blocks:
        assert re.fullmatch(r"!\[[^\]]+\]\(images/p\d+_\d+\.png\)", b["text"])


def _continued(blocks, page):
    """The code block of `page` that continues on the next page."""
    [code] = [b for b in blocks if b["kind"] == "code" and (b["page"], b["page_end"]) == (page, page + 1)]
    return code


def _indent(line):
    return len(line) - len(line.lstrip())


def test_p53_listing_continues_on_p54_with_its_nesting(blocks):
    code = _continued(blocks, 53)
    lines = code["text"].splitlines()
    param = next(l for l in lines if l.strip() == ".param()")
    end_param = next(l for l in lines if l.strip() == ".endParam()")
    assert _indent(end_param) == _indent(param) > 0
    assert not any(b["kind"] == "code" and b["text"].splitlines()[1].strip() == ".endParam()" for b in blocks)


def test_p68_yaml_continues_on_p69_with_its_nesting(blocks):
    code = _continued(blocks, 68)
    assert code["text"].startswith("```yaml\n")
    lines = code["text"].splitlines()
    test2 = next(l for l in lines if l.strip() == "- path: /test2")
    test3 = next(l for l in lines if l.strip() == "- path: /test3")
    assert _indent(test3) == _indent(test2)


def test_lone_closing_braces_join_their_listing(blocks):
    assert not [b for b in blocks if b["kind"] == "code" and b["text"].splitlines()[1:-1] in (["}"], ["    }"])]
    code = _continued(blocks, 85)
    assert [l.strip() for l in code["text"].splitlines()[-3:-1]] == ["}", "}"]


def test_version_keeps_source_pdf_pipeline_version_and_products(sample_pdf, tmp_path):
    from gwdocs.ingest.metadata import file_sha256
    from gwdocs.ingest.pipeline import PIPELINE_VERSION

    version = ingest_pdf(sample_pdf, tmp_path, pages=[55], products=["integration gateway", "PolicyCenter", "policycenter"])
    manifest = json.loads((version / "manifest.json").read_text(encoding="utf-8"))
    assert file_sha256(version / "source.pdf") == manifest["source_sha256"] == file_sha256(sample_pdf)
    assert manifest["source_file"] == sample_pdf.name
    assert manifest["pipeline_version"] == PIPELINE_VERSION
    assert manifest["products"] == ["IntegrationGateway", "PolicyCenter"]
    # Re-ingesting from the kept copy replaces the version in place and keeps name and tags.
    assert ingest_pdf(version / "source.pdf", tmp_path, pages=[55]) == version
    again = json.loads((version / "manifest.json").read_text(encoding="utf-8"))
    assert again["source_file"] == sample_pdf.name and again["products"] == manifest["products"]
    assert file_sha256(version / "source.pdf") == manifest["source_sha256"]
    assert not [p for p in tmp_path.rglob(".*")]  # no temp build left behind


def test_quality_report_has_no_split_listings(ingested):
    from gwdocs.ingest.quality import quality_report

    report = quality_report(ingested)
    assert report["code"]["page_continuations"] == 0
    assert report["pages"]["converted"] == len(PROBE_PAGES)
