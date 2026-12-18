"""Pure unit tests for the ingestion pipeline; none of these need the sample PDF."""

from gwdocs.ingest.code import Span, detect_language, rebuild_code_text
from gwdocs.ingest.images import RenderedImage, select_images
from gwdocs.ingest.metadata import build_toc, parse_cover_text, parse_revision_date, slugify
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
    return build_toc(
        [
            [1, "Overview", 11],
            [2, "Architecture", 13],
            [3, "Technologies", 13],
            [2, "Patterns", 14],
            [2, "Guidelines", 17],
            [3, "Java guidelines", 17],
            [3, "Testing guidelines", 22],
            [1, "Get started", 25],
        ]
    )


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
        _span(110, 711, 'from("file:src/data?noop=true")'),
        _span(130, 722, '.routeId("example route")'),
        # Blank line in the PDF shows up as a double line gap.
        _span(100, 744, "}"),
        # Two spans on the same baseline separated by spaces.
        _span(100, 755, "int"),
        _span(120, 755.4, "x;"),
    ]
    assert rebuild_code_text(spans) == ('public void configure() {\n  from("file:src/data?noop=true")\n      .routeId("example route")\n\n}\nint x;')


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


def test_write_version_copies_source_pdf_and_restores_old_copy_when_swap_fails(tmp_path, monkeypatch):
    import json
    from pathlib import Path

    import pytest

    from gwdocs.ingest.extract import Block
    from gwdocs.ingest.writer import write_version

    pdf = tmp_path / "Guide.pdf"
    pdf.write_bytes(b"%PDF-1.7 fake")
    target = tmp_path / "lib" / "doc" / "1.0_2026-01-01"
    blocks = [Block("heading", 1, "# Intro", [0, 0, 1, 1], ["Intro"], "p1-1")]
    write_version(target, blocks, [], {"v": 1}, source_pdf=pdf)
    assert (target / "source.pdf").read_bytes() == pdf.read_bytes()

    rename = Path.rename

    def failing_rename(self, dest):
        if ".tmp-" in self.name:
            raise PermissionError("locked")
        return rename(self, dest)

    monkeypatch.setattr(Path, "rename", failing_rename)
    monkeypatch.setattr("gwdocs.ingest.writer.RENAME_RETRY_DELAYS", (0, 0))
    with pytest.raises(PermissionError):
        write_version(target, blocks, [], {"v": 2}, source_pdf=pdf)
    assert sorted(p.name for p in target.parent.iterdir()) == [target.name]
    assert json.loads((target / "manifest.json").read_text())["v"] == 1


def test_write_version_retries_a_swap_blocked_for_a_moment(tmp_path, monkeypatch):
    """Antivirus or search indexers briefly lock freshly written files on Windows."""
    import json
    from pathlib import Path

    from gwdocs.ingest.extract import Block
    from gwdocs.ingest.writer import write_version

    target = tmp_path / "lib" / "doc" / "1.0_2026-01-01"
    blocks = [Block("heading", 1, "# Intro", [0, 0, 1, 1], ["Intro"], "p1-1")]
    rename, failures = Path.rename, []

    def flaky_rename(self, dest):
        if ".tmp-" in self.name and len(failures) < 2:
            failures.append(self.name)
            raise PermissionError("[WinError 5] Access is denied")
        return rename(self, dest)

    monkeypatch.setattr(Path, "rename", flaky_rename)
    monkeypatch.setattr("gwdocs.ingest.writer.RENAME_RETRY_DELAYS", (0, 0, 0))
    write_version(target, blocks, [], {"v": 1})
    assert len(failures) == 2
    assert sorted(p.name for p in target.parent.iterdir()) == [target.name]
    assert json.loads((target / "manifest.json").read_text())["v"] == 1


def _release_toc():
    return build_toc(
        [
            [1, "Release notes", 340],
            [2, "Las Leñas: 2024.11.0", 345],
            [3, "What's new", 345],
            [3, "Improvements and resolved issues", 346],
            [2, "Kufri: 2024.7.2", 346],
            [2, "Kufri: 2024.7.1", 346],
            [2, "Kufri: 2024.7.0", 346],
            [3, "What's new", 346],
            [3, "Improvements and resolved issues", 347],
            [3, "Known issues", 347],
        ]
    )


def test_section_tracker_exact_match_does_not_jump_to_a_later_page_or_branch():
    t = SectionTracker(_release_toc())
    t.heading("Integration Gateway 2024.11.0 (Las Leñas)", 345)
    assert t.heading("Improvements and resolved issues", 346)[-1] == "Improvements and resolved issues"
    assert t.heading("Integration Gateway 2024.7.2 (Kufri)", 346) == ["Release notes", "Kufri: 2024.7.2"]
    # Generic heading without a TOC entry of its own: the later "Improvements" entry is out of reach.
    improvements = ["Release notes", "Kufri: 2024.7.2", "Improvements and resolved issues"]
    assert t.heading("Improvements and resolved issues", 346) == improvements
    assert t.heading("Integration Gateway 2024.7.1 (Kufri)", 346) == ["Release notes", "Kufri: 2024.7.1"]
    assert t.heading("Improvements and resolved issues", 346) == ["Release notes", "Kufri: 2024.7.1", "Improvements and resolved issues"]
    assert t.heading("Integration Gateway 2024.7.0 (Kufri)", 346) == ["Release notes", "Kufri: 2024.7.0"]
    assert t.heading("What's new", 346) == ["Release notes", "Kufri: 2024.7.0", "What's new"]
    assert t.heading("Improvements and resolved issues", 347) == ["Release notes", "Kufri: 2024.7.0", "Improvements and resolved issues"]
    assert t.heading("Known issues", 347) == ["Release notes", "Kufri: 2024.7.0", "Known issues"]


def test_section_tracker_weak_match_on_next_entry_with_two_shared_words():
    t = SectionTracker(
        build_toc(
            [
                [1, "Implement apps", 50],
                [2, "Add third-party libraries", 52],
                [2, "API access and authorization", 53],
                [2, "Define REST route parameters", 53],
            ]
        )
    )
    t.heading("Add third-party libraries to Integration Gateway apps", 52)
    t.block(53)
    assert t.heading("Configure API access for Integration Gateway apps", 53) == ["Implement apps", "API access and authorization"]
    assert t.heading("Configure Swagger UI authorization", 53)[-2:] == ["API access and authorization", "Configure Swagger UI authorization"]
    assert t.heading("Define REST route parameters in Integration Gateway", 53) == ["Implement apps", "Define REST route parameters"]


def _properties_toc():
    return build_toc(
        [
            [2, "Camel route properties", 110],
            [3, "App property in code", 116],
            [3, "Property source precedence", 117],
            [2, "Dynamic route properties", 118],
        ]
    )


def test_section_tracker_one_shared_word_is_not_enough():
    t = SectionTracker(_properties_toc())
    assert t.heading("Access an Integration Gateway app property in code", 116)[-1] == "App property in code"
    t.heading("About this task", 116)
    # Only "property" is shared, as with "Procedure"-like subheadings of the previous topic.
    assert t.heading("Access a property from Settings Vault before integration code", 117) == [
        "Camel route properties",
        "App property in code",
        "Access a property from Settings Vault before integration code",
    ]


def test_section_tracker_weak_match_yields_to_a_later_heading_on_the_page():
    t = SectionTracker(
        build_toc(
            [
                [2, "Integration tests", 304],
                [3, "Run integration tests in TeamCity", 305],
                [3, "Tutorial: Integration test", 305],
            ]
        )
    )
    t.block(305)
    later = ["Run integration tests in TeamCity", "Tutorial: Write an integration test for Integration Gateway app"]
    assert t.heading("Test a standalone integration app", 305, later)[-1] == "Test a standalone integration app"
    assert t.heading(later[0], 305, later[1:]) == ["Integration tests", "Run integration tests in TeamCity"]
    assert t.heading(later[1], 305) == ["Integration tests", "Tutorial: Integration test"]


def _code_block(page, lines, x0=100.0, y0=600.0, lang="java", cw=4.0):
    from gwdocs.ingest.code import CodeLayout
    from gwdocs.ingest.extract import Block

    text = "\n".join(lines)
    bbox = [x0, y0, x0 + 200, y0 + 10 * len(lines)]
    return Block("code", page, f"```{lang}\n{text}\n```", bbox, ["S"], code=CodeLayout(text, x0, cw))


def test_join_code_keeps_relative_indentation():
    from gwdocs.ingest.code import CodeLayout, join_code

    first = CodeLayout('.param()\n    .name("a")', 100.0, 4.0)
    second = CodeLayout(".endParam()\n.code(200)", 116.0, 4.0)
    joined = join_code(first, second)
    assert joined.text == '.param()\n    .name("a")\n    .endParam()\n    .code(200)'
    assert joined.x0 == 100.0
    # A continuation further left than the first part indents the first part instead.
    joined = join_code(CodeLayout("  b\n}", 108.0, 4.0), CodeLayout("}", 100.0, 4.0))
    assert joined.text == "    b\n  }\n}" and joined.x0 == 100.0


def test_block_json_has_page_end_defaulting_to_page():
    from gwdocs.ingest.extract import Block

    assert Block("paragraph", 7, "x", [0, 0, 1, 1]).to_json()["page_end"] == 7


def test_merge_page_continuations_joins_listing_across_pages():
    from gwdocs.ingest.extract import Block, merge_page_continuations

    blocks = [
        Block("paragraph", 53, "Intro", [0, 0, 1, 1]),
        _code_block(53, ["rest()", "    .param()", "        .required(true)"], y0=680),
        _code_block(54, [".endParam()", ".code(200)"], x0=116.0, y0=60, lang=""),
        _code_block(55, ["}"], x0=100.0, y0=60, lang="json"),
        Block("paragraph", 55, "After", [0, 100, 1, 101]),
        _code_block(56, ["other()"], y0=60),
    ]
    merged = merge_page_continuations(blocks)
    assert [b.kind for b in merged] == ["paragraph", "code", "paragraph", "code"]
    code = merged[1]
    assert (code.page, code.page_end) == (53, 55)
    assert code.text == "```java\nrest()\n    .param()\n        .required(true)\n    .endParam()\n    .code(200)\n}\n```"
    assert code.to_json()["page_end"] == 55
    assert merged[3].page == merged[3].page_end == 56


def test_merge_page_continuations_skips_gaps_and_non_adjacent_blocks():
    from gwdocs.ingest.extract import Block, merge_page_continuations

    blocks = [
        _code_block(10, ["a()"]),
        _code_block(12, ["b()"]),
        Block("paragraph", 12, "Then:", [0, 700, 1, 710]),
        _code_block(13, ["c()"]),
        Block("image", 13, "![x](images/p13_1.png)", [0, 0, 1, 1]),
        _code_block(14, ["d()"]),
    ]
    assert len(merge_page_continuations(blocks)) == 6


def test_merge_page_continuations_uses_detected_language_when_first_has_none():
    from gwdocs.ingest.extract import merge_page_continuations

    blocks = [_code_block(68, ["rest:", "  paths:"], lang=""), _code_block(69, ["    - path: /x", "      external: false"], lang="")]
    merged = merge_page_continuations(blocks)
    assert len(merged) == 1 and merged[0].text.startswith("```yaml\n")


def test_merge_lone_closers_joins_fragments_in_page_order():
    from gwdocs.ingest.extract import Block, merge_lone_closers

    blocks = [
        _code_block(86, ["}"], x0=100.0, y0=68),
        # Docling emitted the inner closer after the outer one although it sits above it.
        _code_block(86, ["}"], x0=116.0, y0=60),
        Block("list_item", 86, "- next", [0, 90, 1, 100]),
        _code_block(86, ["foo();"], y0=120),
        _code_block(86, [");"], x0=104.0, y0=300),
        _code_block(87, ["}"], y0=60),
    ]
    merged = merge_lone_closers(blocks)
    assert [b.text for b in merged] == [
        "```java\n    }\n}\n```",
        "- next",
        "```java\nfoo();\n );\n```",
        "```java\n}\n```",
    ]
    assert merged[0].bbox == [100.0, 60.0, 316.0, 78.0]


def _write_version(root, blocks, toc, pages):
    import json

    root.mkdir(parents=True)
    manifest = {"page_count": 10, "title": "Doc Title", "pages_converted": pages, "toc": toc}
    (root / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (root / "blocks.jsonl").write_text("\n".join(json.dumps(b) for b in blocks) + "\n", encoding="utf-8")
    return root


def _jb(kind, page, text, path=("A",), page_end=None):
    block = {"id": "", "kind": kind, "page": page, "section_path": list(path), "text": text, "bbox": [0, 0, 1, 1]}
    if page_end is not None:
        block["page_end"] = page_end
    return block


def test_quality_report_on_synthetic_version(tmp_path):
    from gwdocs.ingest.quality import quality_report

    toc = [
        {"level": 1, "title": "A", "page": 1, "path": ["A"]},
        {"level": 2, "title": "B", "page": 2, "path": ["A", "B"]},
        {"level": 1, "title": "C", "page": 3, "path": ["C"]},
    ]
    blocks = [
        _jb("image", 1, "![x](images/p1_1.png)", path=()),
        _jb("heading", 2, "## B", path=("A", "B")),
        _jb("paragraph", 2, 'See "Something" on page 38'),
        _jb("paragraph", 2, "Doc Title"),
        _jb("paragraph", 2, "int x = 1;"),
        _jb("code", 2, "```java\na();\nb();\n```", page_end=3),
        _jb("code", 4, "```\n}\n```"),
        _jb("table", 5, "| a | b |\n|---|---|\n| x |  |"),
        _jb("code", 5, "```yaml\na: 1\n```"),
        _jb("paragraph", 5, "bad \ufffd char \ufffd"),
    ]
    report = quality_report(_write_version(tmp_path / "v", blocks, toc, [1, 2, 3, 4, 5, 6]))
    assert report["blocks"] == 10
    assert report["by_kind"] == {"image": 1, "heading": 1, "paragraph": 4, "code": 3, "table": 1}
    assert report["pages"] == {"total": 10, "converted": 6, "with_blocks": 4, "without_blocks": [3, 6]}
    assert report["toc"] == {"entries": 3, "used": 2, "missing": ["C"]}
    assert report["blocks_without_section"] == 1
    assert report["replacement_chars"] == 2
    assert report["running_header_blocks"] == 1
    assert report["code"] == {
        "total": 3,
        "single_line": 2,
        "languages": {"java": 1, "-": 1, "yaml": 1},
        "page_continuations": 1,
    }
    assert report["tables"] == {"total": 1, "empty_cells": 1}
    assert report["code_like_paragraphs"] == 1
    assert "header_leaks" not in report


def test_import_time_survives_a_reingest_of_the_same_pdf():
    from gwdocs.ingest.version import import_time

    now = "2026-10-14T00:00:00+00:00"
    assert import_time({}, "a" * 64, now) == now  # first import
    previous = {"source_sha256": "a" * 64, "imported_at": "2026-10-01T00:00:00+00:00", "ingested_at": "2026-10-02T00:00:00+00:00"}
    assert import_time(previous, "a" * 64, now) == "2026-10-01T00:00:00+00:00"  # re-ingest keeps it
    assert import_time({**previous, "imported_at": None}, "a" * 64, now) == "2026-10-02T00:00:00+00:00"  # older manifests
    assert import_time(previous, "b" * 64, now) == now  # a different PDF is a new import
