"""Pure unit tests for the ingestion pipeline; none of these need the sample PDF."""
from gwdocs.ingest.code import Span, detect_language, rebuild_code_text
from gwdocs.ingest.images import RenderedImage, select_images
from gwdocs.ingest.metadata import TocEntry, build_toc, parse_cover_text, parse_revision_date, slugify
from gwdocs.ingest.sections import SectionTracker, normalize_title

COVER = (
    "Guidewire Cloud Platform\nIntegration Gateway Framework\nRelease: 2024.11\n"
    "Product Name: Guidewire\nProduct Release: 2024.11\n"
    "Document Name: Integration Gateway Framework\nDocument Revision: 25-September-2026\n"
)


def test_parse_cover_text():
    meta = parse_cover_text(COVER)
    assert meta == {
        "product_name": "Guidewire",
        "release": "2024.11",
        "document_name": "Integration Gateway Framework",
        "revision": "2026-09-25",
    }


def test_parse_cover_text_falls_back_to_release_line():
    meta = parse_cover_text("Some Product\nRelease: 10.2.3\n")
    assert meta["release"] == "10.2.3"
    assert meta["document_name"] is None and meta["revision"] is None


def test_parse_revision_date_formats():
    assert parse_revision_date("25-September-2026") == "2026-09-25"
    assert parse_revision_date("3-Jan-2025") == "2025-01-03"
    assert parse_revision_date("September 5, 2024") == "2024-09-05"
    assert parse_revision_date("not a date") is None


def test_slugify():
    assert slugify("Integration Gateway Framework") == "integration-gateway-framework"
    assert slugify("  PolicyCenter™ Configuration / Guide ") == "policycenter-configuration-guide"


def test_build_toc_skips_blank_and_contents_and_keeps_ancestry():
    toc = build_toc([[1, "Contents", 3], [1, "Overview", 9], [2, " ", 9], [2, "Architecture", 13], [3, "Technologies", 13], [1, "Next", 20]])
    assert [e.title for e in toc] == ["Overview", "Architecture", "Technologies", "Next"]
    assert toc[2].path == ("Overview", "Architecture", "Technologies")
    assert toc[3].path == ("Next",)


def test_normalize_title():
    assert normalize_title("  2  Integration   Gateway: Architecture! ") == "integration gateway architecture"


def _toc():
    return build_toc([
        [1, "Overview", 11],
        [2, "Architecture", 13],
        [3, "Technologies", 13],
        [2, "Patterns", 14],
        [2, "Guidelines", 17],
        [3, "Java guidelines", 17],
        [3, "Testing guidelines", 22],
        [1, "Get started", 25],
    ])


def test_section_tracker_matches_resyncs_and_nests_unknown_headings():
    t = SectionTracker(_toc())
    # Blocks before the first heading get the latest TOC entry starting on an earlier page.
    assert t.block(12) == ["Overview"]
    assert t.heading("Apps in the Marketplace", 12) == ["Overview", "Apps in the Marketplace"]
    assert t.block(12) == ["Overview", "Apps in the Marketplace"]
    # A heading that only contains the TOC title matches on the same page.
    assert t.heading("Integration Gateway architecture", 13) == ["Overview", "Architecture"]
    assert t.heading("Integration Gateway technologies", 13) == ["Overview", "Architecture", "Technologies"]
    # "Patterns" was never seen and "Guidelines" is missing: the page jump skips the former,
    # the lookahead skips the latter, and the exact match wins over the fuzzy "Guidelines".
    assert t.block(17) == ["Overview", "Patterns"]
    assert t.heading("Java guidelines", 17) == ["Overview", "Guidelines", "Java guidelines"]
    assert t.heading("Example", 17) == ["Overview", "Guidelines", "Java guidelines", "Example"]
    assert t.heading("Usage", 17) == ["Overview", "Guidelines", "Java guidelines", "Usage"]
    # A page jump past unmatched entries adopts the last skipped entry.
    assert t.block(30) == ["Get started"]


def test_section_tracker_fuzzy_match_requires_same_page():
    t = SectionTracker(_toc())
    t.heading("Overview", 11)
    assert t.heading("Integration Gateway architecture", 12) == ["Overview", "Integration Gateway architecture"]


def _span(x, y, text, cw=5.0):
    return Span(x0=x, x1=x + cw * len(text), y=y, text=text)


def test_rebuild_code_text_restores_lines_and_indentation():
    spans = [
        _span(100, 700, "public void configure() {"),
        _span(110, 711, "from(\"file:src/data?noop=true\")"),
        _span(130, 722, ".routeId(\"example route\")"),
        # Blank line in the PDF shows up as a double line gap.
        _span(100, 744, "}"),
        # Two spans on the same baseline separated by spaces.
        _span(100, 755, "int"),
        _span(120, 755.4, "x;"),
    ]
    assert rebuild_code_text(spans) == (
        "public void configure() {\n"
        "  from(\"file:src/data?noop=true\")\n"
        "      .routeId(\"example route\")\n"
        "\n"
        "}\n"
        "int x;"
    )


def test_rebuild_code_text_handles_leading_spaces_in_span():
    spans = [_span(100, 700, "a {"), _span(100, 711, "    b;"), _span(100, 722, "}")]
    assert rebuild_code_text(spans) == "a {\n    b;\n}"
    assert rebuild_code_text([]) == ""


def test_detect_language():
    assert detect_language("import org.apache.camel.builder.RouteBuilder;\npublic class A {}") == "java"
    assert detect_language('<?xml version="1.0"?>\n<a/>') == "xml"
    assert detect_language('{\n  "a": 1\n}') == "json"
    assert detect_language("uses gw.api.Foo\nvar x : String = null") == "gosu"
    assert detect_language("a.b.c=1\nfoo.bar = baz") == "properties"
    assert detect_language("spring:\n  kafka:\n    bootstrap: x") == "yaml"
    assert detect_language("./gradlew build\nexport FOO=bar") == "bash"
    assert detect_language("src/\n  main/") == ""


def _img(page, key, w=200, h=100):
    return RenderedImage(page=page, key=key, sha256=key, png=b"", width=w, height=h, caption="")


def test_select_images_drops_decorations_and_tiny_regions():
    images = [_img(p, "logo") for p in (1, 2, 3, 4)] + [_img(2, "diagram"), _img(5, "diagram"), _img(6, "icon", 20, 100), _img(7, "shot")]
    kept, dropped = select_images(images, max_pages=3, min_px=32)
    assert [(i.page, i.key) for i in kept] == [(2, "diagram"), (5, "diagram"), (7, "shot")]
    assert dropped == {"decoration": 4, "tiny": 1}


def test_select_images_keeps_image_repeated_on_three_pages():
    kept, _ = select_images([_img(p, "same") for p in (1, 1, 2, 3)], max_pages=3, min_px=32)
    assert len(kept) == 4


def test_page_runs_groups_contiguous_pages_with_a_cap():
    from gwdocs.ingest.pipeline import page_runs

    assert page_runs([13, 14, 37, 55, 56, 57], max_len=2) == [(13, 14), (37, 37), (55, 56), (57, 57)]
    assert page_runs([]) == []


def test_write_version_overwrites_previous_version_atomically(tmp_path):
    import json

    from gwdocs.ingest.extract import Block
    from gwdocs.ingest.writer import write_version

    target = tmp_path / "doc" / "1.0_2026-01-01"
    image = RenderedImage(page=2, key="k", sha256="s", png=b"png", width=40, height=40, caption="", filename="p2_1.png")
    blocks = [
        Block("heading", 1, "# Intro", [0, 0, 1, 1], ["Intro"], "p1-1"),
        Block("image", 2, "![Figure on page 2](images/p2_1.png)", [0, 0, 1, 1], ["Intro"], "p2-1", image=image),
    ]
    write_version(target, blocks, [image], {"v": 1})
    (target / "stale.txt").write_text("old")
    write_version(target, blocks[:1], [], {"v": 2})

    assert sorted(p.name for p in target.parent.iterdir()) == [target.name]
    assert not (target / "stale.txt").exists() and not any((target / "images").iterdir())
    assert json.loads((target / "manifest.json").read_text())["v"] == 2
    assert (target / "document.md").read_text(encoding="utf-8") == "<!-- page 1 -->\n\n# Intro\n"
    assert json.loads((target / "blocks.jsonl").read_text(encoding="utf-8"))["id"] == "p1-1"
