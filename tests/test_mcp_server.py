"""MCP server over a temporary index with synthetic versions and a fake embedder, plus a stdio smoke test."""

import base64
import hashlib
import importlib
import json
import os
import sys
import threading
import time
from pathlib import Path

import anyio
import pytest
from mcp import Client
from mcp.client.stdio import StdioServerParameters, stdio_client
from test_index_store import FakeEmbedder, b, downgrade_to_format_1
from test_rules_import import INTERNAL_API, SUITE_STUDIO_VERSION, SUITE_VERSION, expected_suite_rules, plugin_zip, suite_zip
from test_rules_metadata import (
    ENTITY_ERRORS,
    HAND_EDITED_ENTITY_XSD,
    INVALID_ENTITY,
    INVALID_PCF,
    NOT_THE_RECORDED,
    OUTSIDE_XSD,
    PCF_ERRORS,
    VALID_ENTITY,
    VALID_PCF,
    VALID_TYPELIST,
    include_unrecorded,
)
from test_rules_studio_import import EXPECTED_GOSU_ERRORS, OTHER_PCF_XSD, pcf_app, studio_dir

from gwdocs import mcp_server
from gwdocs.index import open_index, search
from gwdocs.registry import register_version
from gwdocs.rules import LIMITS, STUDIO_LIMITS, current_ruleset, import_plugin, import_studio

pytestmark = pytest.mark.anyio

DOC = "integration-guide"
TITLE = "Integration Guide"
ROOT, BUILD, ADVANCED, ROUTES = (TITLE,), (TITLE, "Build settings"), (TITLE, "Build settings", "Advanced"), (TITLE, "Camel routes")
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
# A fenced listing with blank lines inside: a naive "cut at the last blank line" would split it.
ROUTE_CODE = "```java\npublic class Routes extends RouteBuilder {\n\n    public void configure() {\n\n" + '        from("direct:a").to("direct:b");\n\n' * 12 + "    }\n}\n```"
TOC = [
    {"level": 1, "title": TITLE, "page": 1, "path": list(ROOT)},
    {"level": 2, "title": "Build settings", "page": 2, "path": list(BUILD)},
    {"level": 3, "title": "Advanced", "page": 3, "path": list(ADVANCED)},
    {"level": 3, "title": "Property source precedence", "page": 3, "path": [*BUILD, "Property source precedence"]},
    {"level": 2, "title": "Camel routes", "page": 3, "path": list(ROUTES)},
]


@pytest.fixture
def anyio_backend():
    return "asyncio"


def blocks(release: str) -> list[dict]:
    filler = " ".join(f"Setting number {i} controls one more aspect of the generated client code." for i in range(30))
    items = [
        b("heading", f"# {TITLE}", ROOT, 1),
        b("paragraph", f"The gateway connects InsuranceSuite to external systems (release {release}).", ROOT, 1),
        b("picture", "![Architecture](images/p1_1.png)", ROOT, 1),
        b("heading", "## Build settings", BUILD, 2),
        b("paragraph", f"The allowOverwrite option enables overwriting of generated code. {filler}", BUILD, 2),
        b("paragraph", "Short paragraph between listings.", BUILD, 2),
        b("code", ROUTE_CODE, BUILD, 2),
        b("table", "| Setting | Description |\n|---|---|\n| specCopy(true) | Saves a local copy of the spec |", BUILD, 2),
        b("paragraph", "Closing remarks for build settings. " * 10, BUILD, 2),
        b("heading", "### Advanced", ADVANCED, 3),
        b("paragraph", "Advanced settings tune the Gradle plugin.", ADVANCED, 3),
        b("heading", "## Camel routes", ROUTES, 3),
        b("paragraph", "Routes are defined with the Camel RouteBuilder.", ROUTES, 3),
    ]
    for i, block in enumerate(items):
        block["id"] = f"p{block['page']}-{i}"
    return items


def make_version(library: Path, release: str) -> Path:
    version_dir = library / DOC / f"{release}_2026-01-01"
    (version_dir / "images").mkdir(parents=True)
    (version_dir / "images" / "p1_1.png").write_bytes(PNG)
    (version_dir / "secret.txt").write_text("not an image", encoding="utf-8")
    manifest = {
        "doc_id": DOC,
        "version_id": version_dir.name,
        "release": release,
        "revision": "2026-01-01",
        "document_name": TITLE,
        "title": TITLE,
        "source_sha256": hashlib.sha256(release.encode()).hexdigest(),
        "page_count": 3,
        "pages_converted": [1, 2, 3],
        "toc": TOC,
        "pipeline_version": "1",
        "products": ["IntegrationGateway"],
        "ingested_at": "2026-10-13T00:00:00+00:00",
    }
    (version_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (version_dir / "blocks.jsonl").write_text("".join(json.dumps(x) + "\n" for x in blocks(release)), encoding="utf-8")
    return version_dir


KEY = f"{DOC}/2024.11_2026-01-01"
OLD_KEY = f"{DOC}/2023.10_2026-01-01"
RULE_TOOLS = {"list_assurance_rules", "check_code", "lookup_internal_api", "get_gosu_conventions", "lookup_gosu_error", "validate_metadata"}
TOOLS = {"search_docs", "get_section", "get_page", "list_documents", "get_image", "get_toc", *RULE_TOOLS}


@pytest.fixture
def index_file(tmp_path) -> Path:
    path = tmp_path / "index.sqlite"
    conn = open_index(path)
    try:
        for release in ("2023.10", "2024.11"):
            register_version(conn, make_version(tmp_path / "library", release), FakeEmbedder())
    finally:
        conn.close()
    return path


@pytest.fixture
def embedder() -> FakeEmbedder:
    return FakeEmbedder()


@pytest.fixture
def server(index_file, embedder):
    return mcp_server.build_server(index_file, embedder_factory=lambda: embedder, warmup=False)


def payload(result) -> dict:
    assert not result.is_error, result.content
    (content,) = result.content
    return json.loads(content.text)


def error_text(result) -> str:
    assert result.is_error
    return result.content[0].text


async def call(server, name: str, **arguments):
    async with Client(server) as client:
        return await client.call_tool(name, arguments)


def section_ids() -> dict[tuple, str]:
    from gwdocs.index.store import section_id

    return {path: section_id(KEY, path) for path in (ROOT, BUILD, ADVANCED, ROUTES)}


# --- discovery -----------------------------------------------------------------------------------


async def test_server_lists_its_tools_with_typed_schemas_and_instructions(server):
    async with Client(server) as client:
        assert client.server_info.name == "gwdocs"
        assert "search_docs" in client.instructions and "get_section" in client.instructions
        assert "list_assurance_rules" in client.instructions and "check_code" in client.instructions
        tools = {tool.name: tool for tool in (await client.list_tools()).tools}
    assert set(tools) == TOOLS
    search = tools["search_docs"]
    props = search.input_schema["properties"]
    assert search.input_schema["required"] == ["query"]
    assert set(props) == {"query", "product", "release", "doc_id", "include_superseded", "limit"}
    assert props["limit"]["default"] == 8 and props["include_superseded"]["default"] is False
    assert all(props[name].get("description") for name in props)
    assert "get_section" in search.description and "identifier" in search.description
    assert tools["get_section"].input_schema["required"] == ["section_id"]
    assert tools["get_page"].input_schema["properties"]["page"]["type"] == "integer"
    assert all(tool.description for tool in tools.values())
    assert tools["check_code"].input_schema["required"] == ["code", "language"]
    assert set(tools["check_code"].input_schema["properties"]) == {"code", "language", "product", "path", "style"}
    style = tools["check_code"].input_schema["properties"]["style"]
    assert (style["type"], style["default"]) == ("boolean", True)
    assert "existing code" in style["description"] and "generate" in style["description"]
    assert tools["lookup_internal_api"].input_schema["required"] == ["symbol"]
    assert "required" not in tools["list_assurance_rules"].input_schema
    assert all(tools[name].annotations.read_only_hint for name in RULE_TOOLS)


# --- search_docs ---------------------------------------------------------------------------------


async def test_search_docs_returns_compact_hits_with_truncated_text(server):
    data = payload(await call(server, "search_docs", query="allowOverwrite"))
    first = data["hits"][0]
    assert set(first) >= {"rank", "score", "document_name", "doc_id", "release", "version_key", "section_id", "section_path", "pages", "text", "truncated"}
    assert first["rank"] == 1 and first["version_key"] == KEY and first["doc_id"] == DOC
    assert first["section_path"] == "Integration Guide > Build settings" and first["pages"] == "2"
    assert first["section_id"] == section_ids()[BUILD]
    assert first["truncated"] is True and len(first["text"]) <= mcp_server.HIT_TEXT_CHARS + 3
    assert "allowOverwrite" in first["text"]
    assert all(hit["release"] == "2024.11" for hit in data["hits"])  # superseded versions excluded by default
    assert any(not hit["truncated"] for hit in data["hits"])


async def test_search_docs_filters_and_limit(server):
    data = payload(await call(server, "search_docs", query="Camel routes", include_superseded=True, limit=50))
    assert {hit["release"] for hit in data["hits"]} == {"2023.10", "2024.11"}
    assert len(data["hits"]) <= mcp_server.MAX_LIMIT
    old = payload(await call(server, "search_docs", query="Camel routes", release="2023.10", include_superseded=True, limit=1))
    assert [hit["version_key"] for hit in old["hits"]] == [OLD_KEY]
    assert payload(await call(server, "search_docs", query="Camel", product="integration gateway"))["hits"]
    empty = payload(await call(server, "search_docs", query="Camel", doc_id="nope"))
    assert empty["hits"] == [] and "hint" in empty
    assert "query" in error_text(await call(server, "search_docs", query="   "))


async def test_embedder_comes_from_the_factory_once_and_stays_warm(index_file):
    made = []

    def factory():
        made.append(FakeEmbedder())
        return made[-1]

    server = mcp_server.build_server(index_file, embedder_factory=factory, warmup=False)
    async with Client(server) as client:
        assert made == []  # nothing loads until the first search
        for query in ("allowOverwrite", "Camel"):
            assert not (await client.call_tool("search_docs", {"query": query})).is_error
    assert len(made) == 1


search_module = importlib.import_module("gwdocs.index.search")
THREAD_WAIT = 5


def start_search(service, query: str, results: dict) -> threading.Thread:
    def run():
        try:
            results[query] = service.search_docs(query)
        except Exception as exc:
            results[query] = exc

    thread = threading.Thread(target=run, name=f"search {query}", daemon=True)
    thread.start()
    return thread


def test_search_docs_embeds_a_query_while_another_search_runs_its_sql(index_file, monkeypatch):
    # Given
    first_in_sql, release_first, second_embedded = threading.Event(), threading.Event(), threading.Event()
    lexical = search_module._lexical

    def blocking_lexical(conn, query, clauses, params):
        if query == "Camel routes":
            first_in_sql.set()
            release_first.wait(3 * THREAD_WAIT)
        return lexical(conn, query, clauses, params)

    class SignallingEmbedder(FakeEmbedder):
        def embed_query(self, text):
            if text == "allowOverwrite":
                second_embedded.set()
            return super().embed_query(text)

    monkeypatch.setattr(search_module, "_lexical", blocking_lexical)
    service = mcp_server.DocsService(index_file, SignallingEmbedder)
    results: dict = {}
    threads = [start_search(service, "Camel routes", results)]
    try:
        assert first_in_sql.wait(THREAD_WAIT)

        # When
        threads.append(start_search(service, "allowOverwrite", results))

        # Then
        assert second_embedded.wait(THREAD_WAIT), "the second search could not embed its query while the first ran its SQL"
        threads[1].join(THREAD_WAIT)
        assert not threads[1].is_alive() and threads[0].is_alive()
    finally:
        release_first.set()
        for thread in threads:
            thread.join(THREAD_WAIT)
    assert not any(thread.is_alive() for thread in threads)
    assert results["allowOverwrite"]["hits"][0]["section_id"] == section_ids()[BUILD]
    assert results["Camel routes"]["hits"]


def test_concurrent_searches_never_embed_two_queries_at_once(index_file):
    # Given
    guard, overlap = threading.Lock(), threading.Event()
    state = {"active": 0, "peak": 0, "queries": []}
    made = []

    class ExclusiveEmbedder(FakeEmbedder):
        def embed_query(self, text):
            with guard:
                state["active"] += 1
                state["peak"] = max(state["peak"], state["active"])
                state["queries"].append(text)
                if state["active"] > 1:
                    overlap.set()
            overlap.wait(0.05)  # a window for another thread to enter if nothing kept it out
            try:
                return super().embed_query(text)
            finally:
                with guard:
                    state["active"] -= 1

    def factory():
        made.append(ExclusiveEmbedder())
        return made[-1]

    service = mcp_server.DocsService(index_file, factory)
    queries = ["allowOverwrite", "Camel routes", "Gradle plugin", "generated code"]
    barrier, results = threading.Barrier(len(queries)), {}

    def run(query):
        barrier.wait(THREAD_WAIT)
        for _ in range(2):
            try:
                results.setdefault(query, []).append(service.search_docs(query))
            except Exception as exc:
                results.setdefault(query, []).append(exc)

    # When
    threads = [threading.Thread(target=run, args=(query,), daemon=True) for query in queries]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(THREAD_WAIT)

    # Then
    assert not any(thread.is_alive() for thread in threads)
    assert state["peak"] == 1 and not overlap.is_set()
    assert len(made) == 1 and state["queries"][0] == "warm up"
    assert sorted(state["queries"][1:]) == sorted(queries * 2)
    assert all(isinstance(data, dict) and data["hits"] for query in queries for data in results[query])


def test_search_docs_returns_the_hits_of_the_index_search_and_loads_the_embedder_once(index_file):
    # Given
    made = []

    def factory():
        made.append(FakeEmbedder())
        return made[-1]

    service = mcp_server.DocsService(index_file, factory)
    calls = [
        ("allowOverwrite", {}, {}),
        ("Camel routes", {"include_superseded": True, "limit": 20}, {"include_superseded": True, "limit": 20}),
        ("Gradle", {"product": "integration gateway"}, {"product": "IntegrationGateway"}),
    ]

    # When
    served = [service.search_docs(query, **options) for query, options, _ in calls]

    # Then
    conn = open_index(index_file)
    try:
        for (query, _, filters), data in zip(calls, served, strict=True):
            expected = search(conn, query, FakeEmbedder(), **filters)
            assert [(hit["version_key"], hit["section_id"], hit["score"]) for hit in data["hits"]] == [(hit.version_key, hit.section_id, round(hit.score, 4)) for hit in expected]
            assert data["hits"]
    finally:
        conn.close()
    assert len(made) == 1


# --- get_section ---------------------------------------------------------------------------------


async def test_get_section_returns_metadata_children_and_markdown(server):
    ids = section_ids()
    data = payload(await call(server, "get_section", section_id=ids[BUILD]))
    assert data["path"] == "Integration Guide > Build settings" and data["document_name"] == TITLE
    assert data["release"] == "2024.11" and data["version_key"] == KEY and data["pages"] == "2"
    assert data["children"] == [{"section_id": ids[ADVANCED], "title": "Advanced"}]
    assert payload(await call(server, "get_section", section_id=ids[ADVANCED]))["parent_section_id"] == ids[BUILD]
    assert data["markdown"].startswith("## Build settings") and "Advanced settings" not in data["markdown"]
    assert data["next_offset"] is None and data["offset"] == 0
    nested = payload(await call(server, "get_section", section_id=ids[BUILD], include_subsections=True))
    assert "Advanced settings tune" in nested["markdown"] and nested["pages"] == "2-3"


async def test_get_section_paginates_on_block_boundaries_outside_code_fences(server):
    section_id = section_ids()[BUILD]
    full = payload(await call(server, "get_section", section_id=section_id))["markdown"]
    assert full.count("```") == 2 and len(full) > 2000
    pieces, offset = [], 0
    async with Client(server) as client:
        while offset is not None:
            data = payload(await client.call_tool("get_section", {"section_id": section_id, "offset": offset, "max_chars": 500}))
            assert data["total_chars"] == len(full)
            pieces.append(data["markdown"])
            offset = data["next_offset"]
            assert len(pieces) < 50
    assert "".join(pieces) == full and len(pieces) > 2
    for piece in pieces:
        assert piece.count("```") % 2 == 0, piece  # never cut inside the listing
    assert any("| Setting |" in piece and "| specCopy(true)" in piece for piece in pieces)  # nor inside the table
    # The listing alone is longer than the budget, so it is returned whole in one piece.
    assert len(ROUTE_CODE) > 500 and any(ROUTE_CODE in piece for piece in pieces)


def test_slice_markdown_cuts_oversized_blocks_at_line_or_word_breaks():
    paragraph = "words " * 300  # one 1800-char block, more than twice the budget
    text, next_offset = mcp_server.slice_markdown(paragraph, 0, 500)
    assert text.endswith("words ") and next_offset == len(text) <= 500
    code = "```\n" + "x = 1\n" * 300 + "```"
    text, next_offset = mcp_server.slice_markdown(code, 0, 500)
    assert text.endswith("x = 1\n") and next_offset == len(text)
    assert mcp_server.slice_markdown("a" * 900, 0, 400) == ("a" * 400, 400)
    assert mcp_server.slice_markdown("short", 0, 500) == ("short", None)
    assert mcp_server.block_boundaries("a\n\n~~~~\nb\n\n~~~\nc\n~~~~\n\nd") == [3, 23]


async def test_get_section_errors_are_tool_errors(server):
    assert "unknown section" in error_text(await call(server, "get_section", section_id="deadbeef"))
    section_id = section_ids()[BUILD]
    assert "offset" in error_text(await call(server, "get_section", section_id=section_id, offset=10**6))


# --- get_page / list_documents / get_toc ----------------------------------------------------------


async def test_get_page_returns_markdown_with_section_paths(server):
    data = payload(await call(server, "get_page", version_key=KEY, page=3))
    assert data["page"] == 3 and data["release"] == "2024.11" and data["page_count"] == 3
    assert [s["path"] for s in data["sections"]] == ["Integration Guide > Build settings > Advanced", "Integration Guide > Camel routes"]
    assert "<!-- section: Integration Guide > Camel routes -->" in data["markdown"]
    assert "unknown document version" in error_text(await call(server, "get_page", version_key="nope/x", page=1))
    assert "out of range" in error_text(await call(server, "get_page", version_key=KEY, page=99))


async def test_list_documents_reports_versions(server):
    docs = payload(await call(server, "list_documents"))["documents"]
    assert [d["version_key"] for d in docs] == [KEY, OLD_KEY]
    current = docs[0]
    assert current["status"] == "current" and docs[1]["status"] == "superseded"
    assert current["release"] == "2024.11" and current["revision"] == "2026-01-01"
    assert current["products"] == ["IntegrationGateway"] and current["chunks"] > 0 and current["page_count"] == 3
    assert "path" not in current  # no local filesystem paths


async def test_get_toc_returns_a_tree_with_resolvable_section_ids(server):
    ids = section_ids()
    data = payload(await call(server, "get_toc", version_key=KEY))
    (root,) = data["toc"]
    assert root["title"] == TITLE and root["section_id"] == ids[ROOT] and root["page"] == 1
    build, routes = root["children"]
    assert build["section_id"] == ids[BUILD] and routes["section_id"] == ids[ROUTES]
    advanced, precedence = build["children"]
    assert advanced["section_id"] == ids[ADVANCED] and precedence["section_id"] is None
    shallow = payload(await call(server, "get_toc", version_key=KEY, max_depth=2))["toc"][0]["children"][0]
    assert "children" not in shallow and shallow["children_omitted"] == 2
    assert "unknown document version" in error_text(await call(server, "get_toc", version_key="nope/x"))


# --- get_image -----------------------------------------------------------------------------------


async def test_get_image_returns_image_content(server):
    result = await call(server, "get_image", version_key=KEY, image_path="images/p1_1.png")
    assert not result.is_error
    (content,) = result.content
    assert content.type == "image" and content.mime_type == "image/png"
    assert base64.b64decode(content.data) == PNG


@pytest.mark.parametrize(
    "image_path", ["../../../index.sqlite", "..\\2023.10_2026-01-01\\images\\p1_1.png", "C:/Windows/win.ini", "/etc/passwd", "secret.txt", "manifest.json", "images/missing.png"]
)
async def test_get_image_rejects_traversal_and_non_images(server, image_path):
    assert error_text(await call(server, "get_image", version_key=KEY, image_path=image_path))


# --- missing index -------------------------------------------------------------------------------


async def test_tools_explain_how_to_build_a_missing_index(tmp_path, embedder):
    missing = tmp_path / "nothing" / "index.sqlite"
    server = mcp_server.build_server(missing, embedder_factory=lambda: embedder, warmup=False)
    async with Client(server) as client:
        for name, args in (("list_documents", {}), ("search_docs", {"query": "x"}), ("get_section", {"section_id": "x"})):
            result = await client.call_tool(name, args)
            assert "gwdocs ingest" in error_text(result)
    assert not missing.parent.exists()  # reading never creates the index


async def test_tools_ask_for_a_reindex_on_an_old_format_index(index_file, embedder):
    conn = open_index(index_file)
    downgrade_to_format_1(conn)
    conn.close()
    server = mcp_server.build_server(index_file, embedder_factory=lambda: embedder, warmup=False)
    async with Client(server) as client:
        for name, args in (("search_docs", {"query": "Camel"}), ("list_documents", {})):
            assert "gwdocs reindex" in error_text(await client.call_tool(name, args))


async def test_warmup_loads_the_embedder_in_the_background(index_file):
    made = []
    server = mcp_server.build_server(index_file, embedder_factory=lambda: made.append(FakeEmbedder()) or made[-1], warmup=True)
    async with Client(server) as client:
        await client.list_tools()
        with anyio.fail_after(5):
            while not made:
                await anyio.sleep(0.01)
        assert not (await client.call_tool("search_docs", {"query": "Camel"})).is_error
    assert len(made) == 1


# --- Cloud Assurance rules -----------------------------------------------------------------------


@pytest.fixture
def rules_library(tmp_path) -> Path:
    library = tmp_path / "rules-library"
    import_plugin(plugin_zip(tmp_path / "plugin"), library)
    return library


@pytest.fixture
def rules_server(index_file, embedder, rules_library):
    return mcp_server.build_server(index_file, embedder_factory=lambda: embedder, warmup=False, library=rules_library)


async def test_list_assurance_rules_summarises_the_current_ruleset(rules_server):
    data = payload(await call(rules_server, "list_assurance_rules"))
    assert set(data) == {"language", "version", "imported_at", "rules", "reference_rules", "internal_api_entries", "limits"}
    assert (data["language"], data["version"], data["internal_api_entries"], data["limits"]) == ("java", "9.9.9", 8, LIMITS)
    assert [rule["id"] for rule in data["rules"]] == [f"JPD-00{n}" for n in range(1, 8)]
    assert data["rules"][0] == {
        "id": "JPD-001",
        "title": "Example JDBC usage",
        "standard": "IS-EXM-0001",
        "level": "ERROR",
        "description": "Follow standard IS-EXM-0001: never open database connections directly.\n- Use the data access API.\n- Ask & review.",
        "applies_to": [],
        "checked": True,
        "patterns": {"classes": 2, "packages": 1},
    }
    assert data["rules"][1]["patterns"] == {"classes": 5, "method_regex": 3, "guard_regexes": 2}
    assert data["rules"][4]["applies_to"] == ["IntegrationGateway"]
    assert data["rules"][6]["patterns"] == {"internal_api": 8} and data["rules"][6]["checked"] is True
    assert data["reference_rules"] == [{"id": "CPD-010", "title": "Example Gosu rule"}, {"id": "JPD-050", "title": "Caf\u00e9 reference rule"}]
    assert payload(await call(rules_server, "list_assurance_rules", language="gosu")) == data
    assert "unknown language 'kotlin'" in error_text(await call(rules_server, "list_assurance_rules", language="kotlin"))


async def test_check_code_returns_findings_version_and_limits(rules_server):
    code = "import com.example.jdbc.Driver;\nimport org.example.log.Logger;\nimport com.example.io.Disk;\n\nclass A {\n    Disk d = new Disk();\n}\n"
    jdbc = {"rule_id": "JPD-001", "standard": "IS-EXM-0001", "level": "ERROR", "line": 1, "match": "com.example.jdbc.Driver", "message": "JDBC is not allowed"}
    logger = {"rule_id": "JPD-005", "standard": None, "level": "WARNING", "line": 2, "match": "org.example.log.Logger", "message": "Use the approved logger"}
    disk = {"rule_id": "JPD-002", "standard": None, "level": "WARNING", "line": 6, "match": "com.example.io.Disk", "message": "File system access is not allowed"}
    data = payload(await call(rules_server, "check_code", code=code, language="java"))
    assert data == {"ruleset_version": "9.9.9", "findings": [jdbc, logger, disk], "limits": LIMITS}
    data = payload(await call(rules_server, "check_code", code=code, language="java", product="policy center", path="C:/app/src/test/java/A.java"))
    assert data["findings"] == [jdbc]
    gosu = payload(await call(rules_server, "check_code", code="uses com.example.internal.Thing\n", language="gosu"))
    assert gosu["findings"] == [
        {
            "rule_id": "JPD-007",
            "standard": None,
            "level": "WARNING",
            "line": 1,
            "match": "com.example.internal.Thing",
            "message": "Replace it with com.example.api.Thing",
            "replacement": "com.example.api.Thing",
        }
    ]
    assert "unknown language 'kotlin'" in error_text(await call(rules_server, "check_code", code=code, language="kotlin"))


async def test_lookup_internal_api_finds_the_key_or_related_keys(rules_server):
    async with Client(rules_server) as client:

        async def lookup(symbol):
            return payload(await client.call_tool("lookup_internal_api", {"symbol": symbol}))

        assert await lookup("com.example.internal.Thing") == {
            "ruleset_version": "9.9.9",
            "symbol": "com.example.internal.Thing",
            "match": {"key": "com.example.internal.Thing", "replacement": "com.example.api.Thing", "level": "WARNING"},
            "related": [],
            "truncated": False,
        }
        compute = {"key": "com.example.internal.Util.compute()", "replacement": None, "level": "WARNING"}
        for symbol in ("com.example.internal.Util", "com.example.internal.Util.compute", "com.example.internal.Util.other()"):
            data = await lookup(symbol)
            assert (data["match"], data["related"], data["truncated"]) == (None, [compute], False), symbol
        assert (await lookup("com.example.internal.G"))["related"] == [{"key": "com.example.internal.Gone", "replacement": None, "level": "ERROR", "remove": True}]
        assert (await lookup("com.example.nothing.Here"))["related"] == []
        assert "symbol" in error_text(await client.call_tool("lookup_internal_api", {"symbol": "  "}))


async def test_lookup_internal_api_caps_related_keys(tmp_path, index_file, embedder):
    library = tmp_path / "big-library"
    many = "".join(f"com.example.big.Box.call{n:02d}()=none\n" for n in range(25))
    import_plugin(plugin_zip(tmp_path / "big", name_value=many + INTERNAL_API), library)
    server = mcp_server.build_server(index_file, embedder_factory=lambda: embedder, warmup=False, library=library)
    data = payload(await call(server, "lookup_internal_api", symbol="com.example.big.Box"))
    assert data["truncated"] is True
    assert [item["key"] for item in data["related"]] == [f"com.example.big.Box.call{n:02d}()" for n in range(20)]


async def test_rule_tools_ask_for_an_import_without_a_ruleset(tmp_path, index_file, embedder):
    library = tmp_path / "empty-library"
    server = mcp_server.build_server(index_file, embedder_factory=lambda: embedder, warmup=False, library=library)
    async with Client(server) as client:
        for name, args in (
            ("list_assurance_rules", {}),
            ("check_code", {"code": "class A {}", "language": "java"}),
            ("lookup_internal_api", {"symbol": "com.example.internal.Thing"}),
        ):
            assert "gwdocs rules import <zip>" in error_text(await client.call_tool(name, args))
    assert not library.exists()


async def test_rule_tools_work_without_a_documentation_index(tmp_path, embedder, rules_library):
    missing = tmp_path / "nothing" / "index.sqlite"
    server = mcp_server.build_server(missing, embedder_factory=lambda: embedder, warmup=False, library=rules_library)
    async with Client(server) as client:
        assert payload(await client.call_tool("list_assurance_rules", {}))["version"] == "9.9.9"
        assert payload(await client.call_tool("check_code", {"code": "class A {}", "language": "java"}))["findings"] == []
        assert "gwdocs ingest" in error_text(await client.call_tool("list_documents", {}))
    assert not missing.parent.exists()


# --- InsuranceSuite Cloud Assurance rules --------------------------------------------------------


def suite_section(*indexes: int) -> dict:
    rules = expected_suite_rules()
    return {
        "version": SUITE_VERSION,
        "studio_version": SUITE_STUDIO_VERSION,
        "rules": [
            {
                "id": rules[i]["id"],
                "title": rules[i]["title"],
                "language": rules[i]["language"],
                "standard": rules[i]["standard"],
                "level": rules[i]["level"],
                "description": rules[i]["description"],
                "checked": False,
            }
            for i in indexes
        ],
    }


async def test_list_assurance_rules_adds_the_insurancesuite_section_for_java_and_gosu(rules_library, tmp_path, index_file, embedder):
    server = rules_server_of(rules_library, index_file, embedder)
    async with Client(server) as client:
        before = [payload(await client.call_tool("list_assurance_rules", {"language": language})) for language in ("java", "gosu")]
    import_plugin(suite_zip(tmp_path / "suite"), rules_library)
    async with Client(server) as client:
        java, gosu = [payload(await client.call_tool("list_assurance_rules", {"language": language})) for language in ("java", "gosu")]
    assert java == {**before[0], "insurancesuite": suite_section(5, 6)}
    assert gosu == {**before[1], "insurancesuite": suite_section(0, 1, 6)}
    assert java["insurancesuite"]["rules"][0] == {
        "id": "JPD-001",
        "title": "Example JDBC usage",
        "language": "JAVA",
        "standard": "IS-EXM-0001",
        "level": "ERROR",
        "description": "Follow standard IS-EXM-0001: never open database connections directly.\n- Use the data access API.\n- Ask & review.",
        "checked": False,
    }


async def test_list_assurance_rules_for_xml_json_and_yaml_returns_only_the_insurancesuite_section(rules_library, tmp_path, index_file, embedder):
    import_plugin(suite_zip(tmp_path / "suite"), rules_library)
    server = rules_server_of(rules_library, index_file, embedder)
    async with Client(server) as client:
        listed = {language: payload(await client.call_tool("list_assurance_rules", {"language": language})) for language in ("xml", "json", "yaml")}
        unknown = error_text(await client.call_tool("list_assurance_rules", {"language": "kotlin"}))
    assert listed == {"xml": {"insurancesuite": suite_section(4, 6)}, "json": {"insurancesuite": suite_section(2, 6)}, "yaml": {"insurancesuite": suite_section(3, 6)}}
    assert "unknown language 'kotlin'; expected java, gosu, xml, json or yaml" in unknown


async def test_list_assurance_rules_with_only_the_insurancesuite_ruleset(tmp_path, index_file, embedder):
    library = tmp_path / "suite-only"
    import_plugin(suite_zip(tmp_path / "suite"), library)
    async with Client(rules_server_of(library, index_file, embedder)) as client:
        java = payload(await client.call_tool("list_assurance_rules", {}))
        gosu = payload(await client.call_tool("list_assurance_rules", {"language": "gosu"}))
        check = error_text(await client.call_tool("check_code", {"code": "class A {}", "language": "java"}))
    assert (java, gosu) == ({"insurancesuite": suite_section(5, 6)}, {"insurancesuite": suite_section(0, 1, 6)})
    assert "gwdocs rules import <zip>" in check


async def test_xml_rules_without_the_insurancesuite_ruleset_ask_for_its_import(rules_library, index_file, embedder):
    async with Client(rules_server_of(rules_library, index_file, embedder)) as client:
        text = error_text(await client.call_tool("list_assurance_rules", {"language": "xml"}))
    assert text == (
        f"Error executing tool list_assurance_rules: No InsuranceSuite Cloud Assurance ruleset has been imported into {rules_library}. Ask the user to import the "
        "InsuranceSuite Cloud Assurances plugin with `gwdocs rules import <zip>`."
    )


async def test_check_code_is_unchanged_by_the_insurancesuite_ruleset(rules_library, tmp_path, index_file, embedder):
    java = "import com.example.jdbc.Driver;\n\nclass A {\n    Driver d;\n}\n"
    gosu = "uses com.example.jdbc.Driver\nuses com.example.internal.Thing\n\nvar d = new Driver()\n"
    server = rules_server_of(rules_library, index_file, embedder)
    async with Client(server) as client:
        before = [
            payload(await client.call_tool("check_code", {"code": java, "language": "java"})),
            payload(await client.call_tool("check_code", {"code": gosu, "language": "gosu"})),
        ]
    import_plugin(suite_zip(tmp_path / "suite"), rules_library)
    async with Client(server) as client:
        after = [
            payload(await client.call_tool("check_code", {"code": java, "language": "java"})),
            payload(await client.call_tool("check_code", {"code": gosu, "language": "gosu"})),
        ]
    assert after == before
    assert [[finding["rule_id"] for finding in result["findings"]] for result in before] == [["JPD-001", "JPD-001"], ["JPD-001", "JPD-007", "JPD-001"]]


# --- Guidewire Studio inspections ----------------------------------------------------------------

STUDIO_GOSU = "uses com.example.internal.Thing\n\nvar d = new Date()\nvar e = new Date(1)\n"
THING = {
    "rule_id": "JPD-007",
    "standard": None,
    "level": "WARNING",
    "line": 1,
    "match": "com.example.internal.Thing",
    "message": "Replace it with com.example.api.Thing",
    "replacement": "com.example.api.Thing",
}
NEW_DATE = {"rule_id": "XT-026", "standard": None, "level": "WARNING", "line": 3, "match": "new Date()", "message": "Use the example date utility"}


@pytest.fixture
def studio_library(tmp_path, rules_library) -> Path:
    import_studio(studio_dir(tmp_path / "app"), rules_library)
    return rules_library


def rules_server_of(library, index_file, embedder):
    return mcp_server.build_server(index_file, embedder_factory=lambda: embedder, warmup=False, library=library)


async def test_instructions_and_tools_point_to_the_gosu_conventions(server):
    async with Client(server) as client:
        assert "get_gosu_conventions" in client.instructions and "Studio" in client.instructions
        tools = {tool.name: tool for tool in (await client.list_tools()).tools}
    assert "required" not in tools["get_gosu_conventions"].input_schema
    assert not tools["get_gosu_conventions"].input_schema.get("properties")
    assert "Studio" in tools["check_code"].description and "Studio" in tools["list_assurance_rules"].description


async def test_check_code_on_gosu_adds_the_studio_findings(studio_library, index_file, embedder):
    server = rules_server_of(studio_library, index_file, embedder)
    data = payload(await call(server, "check_code", code=STUDIO_GOSU, language="gosu"))
    assert data == {"ruleset_version": "9.9.9", "studio_version": "7.7.7", "findings": [THING, NEW_DATE], "limits": f"{LIMITS} {STUDIO_LIMITS}"}


async def test_check_code_on_gosu_reports_a_redundant_semicolon_with_the_inspection_title(studio_library, index_file, embedder):
    server = rules_server_of(studio_library, index_file, embedder)
    data = payload(await call(server, "check_code", code='var d = new Date();\nvar s = "x;"\n', language="gosu"))
    semicolon = {"rule_id": "XT-009", "standard": None, "level": "INFO", "line": 1, "match": ";", "message": "Example semicolon"}
    assert data["findings"] == [semicolon, {**NEW_DATE, "line": 1}]


async def test_check_code_on_gosu_with_only_the_studio_ruleset(tmp_path, index_file, embedder):
    library = tmp_path / "studio-only"
    import_studio(studio_dir(tmp_path / "app"), library)
    server = rules_server_of(library, index_file, embedder)
    async with Client(server) as client:
        data = payload(await client.call_tool("check_code", {"code": STUDIO_GOSU, "language": "gosu"}))
        assert data == {"ruleset_version": None, "studio_version": "7.7.7", "findings": [NEW_DATE], "limits": STUDIO_LIMITS}
        assert "gwdocs rules import <zip>" in error_text(await client.call_tool("check_code", {"code": "class A {}", "language": "java"}))
        assert "gwdocs rules import <zip>" in error_text(await client.call_tool("list_assurance_rules", {}))
        listed = payload(await client.call_tool("list_assurance_rules", {"language": "gosu"}))
    assert set(listed) == {"studio", "limits"} and listed["limits"] == STUDIO_LIMITS
    assert [rule["id"] for rule in listed["studio"]["rules"]] == ["XT-026", "XT-009", "XT-030", "GS-002"]


async def test_java_check_code_and_rules_are_unchanged_by_a_studio_ruleset(rules_library, tmp_path, index_file, embedder):
    code = "import com.example.jdbc.Driver;\n\nclass A {\n    Object d = new Date();\n}\n"
    server = rules_server_of(rules_library, index_file, embedder)
    async with Client(server) as client:
        before = [payload(await client.call_tool("check_code", {"code": code, "language": "java"})), payload(await client.call_tool("list_assurance_rules", {}))]
    import_studio(studio_dir(tmp_path / "app"), rules_library)
    async with Client(server) as client:
        after = [payload(await client.call_tool("check_code", {"code": code, "language": "java"})), payload(await client.call_tool("list_assurance_rules", {}))]
    assert after == before
    assert set(before[0]) == {"ruleset_version", "findings", "limits"} and [f["rule_id"] for f in before[0]["findings"]] == ["JPD-001"]


async def test_list_assurance_rules_for_gosu_adds_the_studio_section(studio_library, index_file, embedder):
    server = rules_server_of(studio_library, index_file, embedder)
    async with Client(server) as client:
        java = payload(await client.call_tool("list_assurance_rules", {}))
        gosu = payload(await client.call_tool("list_assurance_rules", {"language": "gosu"}))
    assert "studio" not in java
    assert {key: value for key, value in gosu.items() if key != "studio"} == java
    studio = gosu["studio"]
    assert set(studio) == {"version", "imported_at", "rules"} and studio["version"] == "7.7.7"
    assert studio["imported_at"] == current_ruleset(studio_library, "studio")["imported_at"]
    assert studio["rules"][0] == {
        "id": "XT-026",
        "title": "Example use of new Date",
        "group": "Example general",
        "language": "Gosu",
        "level": "WARNING",
        "enabled_by_default": True,
        "description": "Reports new Date().",
        "checked": True,
    }
    assert [(rule["id"], rule["checked"]) for rule in studio["rules"]] == [("XT-026", True), ("XT-009", True), ("XT-030", True), ("GS-002", False)]


SEMICOLON = {"rule_id": "XT-009", "standard": None, "level": "INFO", "line": 1, "match": ";", "message": "Example semicolon"}


async def test_check_code_with_style_false_leaves_out_the_style_findings(studio_library, index_file, embedder):
    server = rules_server_of(studio_library, index_file, embedder)
    code = "var d = new Date();\nvar e = 1;\n"
    result = {"ruleset_version": "9.9.9", "studio_version": "7.7.7", "limits": f"{LIMITS} {STUDIO_LIMITS}"}
    async with Client(server) as client:
        omitted = payload(await client.call_tool("check_code", {"code": code, "language": "gosu"}))
        on = payload(await client.call_tool("check_code", {"code": code, "language": "gosu", "style": True}))
        off = payload(await client.call_tool("check_code", {"code": code, "language": "gosu", "style": False}))
    assert omitted == on == {**result, "findings": [SEMICOLON, {**NEW_DATE, "line": 1}, {**SEMICOLON, "line": 2}]}
    assert off == {**result, "findings": [{**NEW_DATE, "line": 1}]}


async def test_check_code_default_is_unchanged_and_java_ignores_style(studio_library, index_file, embedder):
    server = rules_server_of(studio_library, index_file, embedder)
    java = "import com.example.jdbc.Driver;\n\nclass A {\n    private int count = 1;\n}\n"
    async with Client(server) as client:
        gosu = payload(await client.call_tool("check_code", {"code": 'var d = new Date();\nvar s = "x;"\n', "language": "gosu"}))
        java_on = payload(await client.call_tool("check_code", {"code": java, "language": "java"}))
        java_off = payload(await client.call_tool("check_code", {"code": java, "language": "java", "style": False}))
    assert gosu == {"ruleset_version": "9.9.9", "studio_version": "7.7.7", "findings": [SEMICOLON, {**NEW_DATE, "line": 1}], "limits": f"{LIMITS} {STUDIO_LIMITS}"}
    assert java_off == java_on and [finding["rule_id"] for finding in java_on["findings"]] == ["JPD-001"]


async def test_list_assurance_rules_marks_the_style_inspections(studio_library, index_file, embedder):
    rules = payload(await call(rules_server_of(studio_library, index_file, embedder), "list_assurance_rules", language="gosu"))["studio"]["rules"]
    assert [rule["id"] for rule in rules if "style" in rule] == ["XT-009"]
    assert rules[1] == {
        "id": "XT-009",
        "title": "Example semicolon",
        "group": "Example style",
        "language": "Gosu",
        "level": "INFO",
        "enabled_by_default": False,
        "description": "Reports a semicolon.",
        "checked": True,
        "style": True,
    }


async def test_get_gosu_conventions_returns_the_studio_conventions(studio_library, index_file, embedder):
    server = rules_server_of(studio_library, index_file, embedder)
    data = payload(await call(server, "get_gosu_conventions"))
    assert data == {"version": "7.7.7", "conventions": current_ruleset(studio_library, "studio")["conventions"]}
    assert data["conventions"]["live_templates"][0]["name"] == "exif"


async def test_studio_tools_ask_for_an_import_without_a_ruleset(tmp_path, index_file, embedder, rules_library):
    empty = tmp_path / "empty-library"
    async with Client(rules_server_of(empty, index_file, embedder)) as client:
        text = error_text(await client.call_tool("check_code", {"code": "var a = 1", "language": "gosu"}))
        assert "gwdocs rules import <zip>" in text and "gwdocs rules import <application directory>" in text
        text = error_text(await client.call_tool("list_assurance_rules", {"language": "gosu"}))
        assert "gwdocs rules import <zip>" in text and "gwdocs rules import <application directory>" in text
        assert "gwdocs rules import <application directory>" in error_text(await client.call_tool("get_gosu_conventions", {}))
    assert not empty.exists()
    async with Client(rules_server_of(rules_library, index_file, embedder)) as client:
        assert "gwdocs rules import <application directory>" in error_text(await client.call_tool("get_gosu_conventions", {}))


async def test_lookup_gosu_error_is_described_and_named_in_the_instructions(server):
    async with Client(server) as client:
        assert "lookup_gosu_error" in client.instructions
        tools = {tool.name: tool for tool in (await client.list_tools()).tools}
    tool = tools["lookup_gosu_error"]
    assert tool.input_schema["required"] == ["text"] and set(tool.input_schema["properties"]) == {"text", "limit"}
    assert tool.input_schema["properties"]["limit"]["default"] == 10
    assert all(tool.input_schema["properties"][name].get("description") for name in ("text", "limit"))
    assert "compile" in tool.description and "build" in tool.description and "Studio" in tool.description


async def test_lookup_gosu_error_finds_the_catalog_entries_of_a_key_or_a_message(studio_library, index_file, embedder):
    assert current_ruleset(studio_library, "studio")["gosu_errors"] == EXPECTED_GOSU_ERRORS
    server = rules_server_of(studio_library, index_file, embedder)
    async with Client(server) as client:

        async def lookup(**arguments):
            return payload(await client.call_tool("lookup_gosu_error", arguments))

        assert await lookup(text="MSG_EX_ARGUMENTS") == {
            "version": "7.7.7",
            "text": "MSG_EX_ARGUMENTS",
            "matches": [{"key": "MSG_EX_ARGUMENTS", "message": "Expected {0} example arguments but found {1}"}],
            "truncated": False,
        }
        assert [m["key"] for m in (await lookup(text="Foo.gs:12: error: Cannot use 'x' as an example value"))["matches"]] == ["MSG_EX_QUOTED"]
        limited = await lookup(text="example symbol arguments example", limit=1)
        assert [m["key"] for m in limited["matches"]] == ["MSG_EX_UNKNOWN_SYMBOL"] and limited["truncated"] is True
        assert "text" in error_text(await client.call_tool("lookup_gosu_error", {"text": "  "}))


@pytest.fixture
def old_studio_library(studio_library) -> Path:
    """A Studio ruleset imported before `gosu_errors` existed."""
    path = studio_library / "rules" / "studio" / "7.7.7" / "ruleset.json"
    ruleset = json.loads(path.read_text(encoding="utf-8"))
    del ruleset["gosu_errors"]
    path.write_text(json.dumps(ruleset), encoding="utf-8")
    return studio_library


async def test_lookup_gosu_error_asks_to_import_the_application_again_for_an_older_studio_ruleset(old_studio_library, index_file, embedder):
    text = error_text(await call(rules_server_of(old_studio_library, index_file, embedder), "lookup_gosu_error", text="MSG_EX_ARGUMENTS"))
    assert "7.7.7" in text and "again" in text and "gwdocs rules import <application directory>" in text


async def test_an_older_studio_ruleset_still_serves_the_conventions_and_the_checks(old_studio_library, index_file, embedder):
    server = rules_server_of(old_studio_library, index_file, embedder)
    async with Client(server) as client:
        conventions = payload(await client.call_tool("get_gosu_conventions", {}))
        checked = payload(await client.call_tool("check_code", {"code": STUDIO_GOSU, "language": "gosu"}))
    assert conventions["version"] == "7.7.7" and conventions["conventions"]["live_templates"][0]["name"] == "exif"
    assert checked["studio_version"] == "7.7.7" and checked["findings"] == [THING, NEW_DATE]


async def test_lookup_gosu_error_without_a_studio_ruleset_asks_for_the_import(tmp_path, index_file, embedder, rules_library):
    empty = tmp_path / "empty-library"
    for library in (empty, rules_library):
        text = error_text(await call(rules_server_of(library, index_file, embedder), "lookup_gosu_error", text="MSG_EX_ARGUMENTS"))
        assert text == f"Error executing tool lookup_gosu_error: {mcp_server.MISSING_STUDIO_RULESET.format(library=library)}"
    assert not empty.exists()


# --- metadata validation -------------------------------------------------------------------------


async def test_validate_metadata_is_described_and_named_in_the_instructions(server):
    async with Client(server) as client:
        assert "validate_metadata" in client.instructions and ".eti" in client.instructions and ".ttx" in client.instructions
        assert ".pcf" in client.instructions and "widget ids" in client.instructions
        tools = {tool.name: tool for tool in (await client.list_tools()).tools}
    tool = tools["validate_metadata"]
    assert tool.input_schema["required"] == ["content", "kind"] and set(tool.input_schema["properties"]) == {"content", "kind", "product"}
    assert tool.input_schema["properties"]["kind"]["enum"] == ["entity", "typelist", "pcf"]
    assert all(tool.input_schema["properties"][name].get("description") for name in ("content", "kind", "product"))
    assert "datamodel.xsd" in tool.description and "typelists.xsd" in tool.description and "not" in tool.description
    assert "pcf.xsd" in tool.description and "widget ids" in tool.description


async def test_validate_metadata_checks_content_against_the_studio_schemas(studio_library, index_file, embedder):
    async with Client(rules_server_of(studio_library, index_file, embedder)) as client:

        async def validate(**arguments):
            return payload(await client.call_tool("validate_metadata", arguments))

        assert await validate(content=VALID_TYPELIST, kind="typelist") == {"version": "7.7.7", "schema": "typelists.xsd", "valid": True, "errors": []}
        assert await validate(content=INVALID_ENTITY, kind="entity") == {"version": "7.7.7", "schema": "datamodel.xsd", "valid": False, "errors": ENTITY_ERRORS}
        assert "content" in error_text(await client.call_tool("validate_metadata", {"content": "  ", "kind": "entity"}))
        assert error_text(await client.call_tool("validate_metadata", {"content": VALID_TYPELIST, "kind": "view"}))


async def test_validate_metadata_refuses_a_hand_edited_schema(studio_library, tmp_path, index_file, embedder):
    # Given
    import_studio(pcf_app(tmp_path / "pcf-app"), studio_library)
    studio = studio_library.resolve() / "rules" / "studio" / "7.7.7" / "schemas"
    pcf_dir = studio_library.resolve() / "rules" / "pcf" / "ExampleCenter"
    include_unrecorded(studio, "typelists.xsd", 'schemaLocation="typecode.xsd"', 'schemaLocation="extra.xsd"')
    (studio / "datamodel.xsd").write_text(HAND_EDITED_ENTITY_XSD, encoding="utf-8")
    include_unrecorded(pcf_dir, "pcf.xsd", '<xs:element name="PCF">', '<xs:include schemaLocation="extra.xsd"/>\n  <xs:element name="PCF">')
    server = rules_server_of(studio_library, index_file, embedder)

    # When
    typelist = error_text(await call(server, "validate_metadata", content=VALID_TYPELIST, kind="typelist"))
    entity = error_text(await call(server, "validate_metadata", content=VALID_ENTITY, kind="entity"))
    pcf = error_text(await call(server, "validate_metadata", content=VALID_PCF, kind="pcf"))

    # Then
    def refused(name, directory):
        error = NOT_THE_RECORDED.format(name=name, directory=directory)
        return f"Error executing tool validate_metadata: {mcp_server.MISSING_SCHEMA_FILE.format(error=error)}"

    assert typelist == refused("typelists.xsd", studio)
    assert entity == refused("datamodel.xsd", studio)
    assert pcf == refused("pcf.xsd", pcf_dir)
    assert "OUTSIDE-ONLY-VALUE" not in typelist + entity + pcf


async def test_validate_metadata_refuses_an_included_schema_whose_content_was_not_recorded(studio_library, index_file, embedder):
    # Given
    (studio_library / "rules" / "studio" / "7.7.7" / "schemas" / "typecode.xsd").write_text(OUTSIDE_XSD, encoding="utf-8")
    server = rules_server_of(studio_library, index_file, embedder)

    # When
    text = error_text(await call(server, "validate_metadata", content=VALID_TYPELIST, kind="typelist"))

    # Then
    assert text.startswith("Error executing tool validate_metadata: cannot compile the metadata schema typelists.xsd: it references ")
    assert text.endswith("/typecode.xsd, not recorded in the imported ruleset")
    assert "OUTSIDE-ONLY-VALUE" not in text


async def test_validate_metadata_refuses_a_pcf_schema_without_a_recorded_sha256(rules_library, tmp_path, index_file, embedder):
    # Given
    import_studio(pcf_app(tmp_path / "pcf-app"), rules_library)
    pcf_dir = rules_library.resolve() / "rules" / "pcf" / "ExampleCenter"
    record = json.loads((pcf_dir / "schema.json").read_text(encoding="utf-8"))
    del record["sha256"]
    (pcf_dir / "schema.json").write_text(json.dumps(record), encoding="utf-8")
    server = rules_server_of(rules_library, index_file, embedder)

    # When
    text = error_text(await call(server, "validate_metadata", content=VALID_PCF, kind="pcf"))

    # Then
    error = NOT_THE_RECORDED.format(name="pcf.xsd", directory=pcf_dir)
    assert text == f"Error executing tool validate_metadata: {mcp_server.MISSING_SCHEMA_FILE.format(error=error)}"


async def test_validate_metadata_without_a_studio_ruleset_asks_for_the_import(tmp_path, index_file, embedder, rules_library):
    empty = tmp_path / "empty-library"
    for library in (empty, rules_library):
        text = error_text(await call(rules_server_of(library, index_file, embedder), "validate_metadata", content=VALID_TYPELIST, kind="typelist"))
        assert text == f"Error executing tool validate_metadata: {mcp_server.MISSING_STUDIO_RULESET.format(library=library)}"
    assert not empty.exists()


@pytest.fixture
def schemaless_library(tmp_path) -> Path:
    """A Studio ruleset imported from an application whose Studio plugin has no metadata schemas."""
    library = tmp_path / "schemaless-library"
    import_plugin(plugin_zip(tmp_path / "plugin"), library)
    import_studio(studio_dir(tmp_path / "app", schemas=None), library)
    return library


@pytest.fixture
def pre_schemas_library(studio_library) -> Path:
    """A Studio ruleset imported before `schemas` existed."""
    path = studio_library / "rules" / "studio" / "7.7.7" / "ruleset.json"
    ruleset = json.loads(path.read_text(encoding="utf-8"))
    del ruleset["schemas"]
    path.write_text(json.dumps(ruleset), encoding="utf-8")
    return studio_library


async def test_validate_metadata_asks_to_import_the_application_again_without_schemas(schemaless_library, pre_schemas_library, index_file, embedder):
    for library in (schemaless_library, pre_schemas_library):
        text = error_text(await call(rules_server_of(library, index_file, embedder), "validate_metadata", content=VALID_TYPELIST, kind="typelist"))
        assert text == f"Error executing tool validate_metadata: {mcp_server.MISSING_SCHEMAS.format(version='7.7.7', library=library)}"
        assert "again" in text and "gwdocs rules import <application directory>" in text


async def test_validate_metadata_asks_to_import_again_when_the_schemas_are_not_a_mapping(studio_library, index_file, embedder):
    # Given
    path = studio_library / "rules" / "studio" / "7.7.7" / "ruleset.json"
    ruleset = json.loads(path.read_text(encoding="utf-8"))
    ruleset["schemas"] = ["datamodel.xsd", "typelists.xsd"]
    path.write_text(json.dumps(ruleset), encoding="utf-8")

    # When
    text = error_text(await call(rules_server_of(studio_library, index_file, embedder), "validate_metadata", content=VALID_TYPELIST, kind="typelist"))

    # Then
    assert text == f"Error executing tool validate_metadata: {mcp_server.MISSING_SCHEMAS.format(version='7.7.7', library=studio_library)}"


async def test_a_studio_ruleset_without_schemas_still_serves_the_other_studio_tools(schemaless_library, index_file, embedder):
    async with Client(rules_server_of(schemaless_library, index_file, embedder)) as client:
        checked = payload(await client.call_tool("check_code", {"code": STUDIO_GOSU, "language": "gosu"}))
        conventions = payload(await client.call_tool("get_gosu_conventions", {}))
        errors = payload(await client.call_tool("lookup_gosu_error", {"text": "MSG_EX_ARGUMENTS"}))
    assert checked["studio_version"] == "7.7.7" and checked["findings"] == [THING, NEW_DATE]
    assert conventions == {"version": "7.7.7", "conventions": current_ruleset(schemaless_library, "studio")["conventions"]}
    assert [match["key"] for match in errors["matches"]] == ["MSG_EX_ARGUMENTS"]


# --- stdio ---------------------------------------------------------------------------------------


async def test_stdio_server_starts_without_heavy_imports(index_file, tmp_path):
    """Launch `python -m gwdocs.mcp_server` and talk to it over stdio.

    `-X importtime` makes the interpreter log every module it imports to stderr, so the captured stderr
    proves docling/torch/sentence_transformers were never imported, without a debug hook in the server.
    Warm-up is disabled because it imports the embedding model on purpose.
    """
    errlog_path = tmp_path / "stderr.log"
    env = {**os.environ, "GWDOCS_HOME": str(tmp_path / "library"), "GWDOCS_INDEX": str(index_file), "GWDOCS_MCP_WARMUP": "0"}
    params = StdioServerParameters(command=sys.executable, args=["-X", "importtime", "-m", "gwdocs.mcp_server"], env=env)
    started = time.perf_counter()
    with open(errlog_path, "w", encoding="utf-8") as errlog:
        async with Client(stdio_client(params, errlog=errlog)) as client:
            ready = time.perf_counter() - started
            names = {tool.name for tool in (await client.list_tools()).tools}
            docs = payload(await client.call_tool("list_documents", {}))["documents"]
    assert names == TOOLS
    assert [d["version_key"] for d in docs] == [KEY, OLD_KEY]
    imported = {line.rsplit("|", 1)[-1].strip().split(".")[0] for line in errlog_path.read_text(encoding="utf-8").splitlines() if line.startswith("import time:")}
    assert "mcp" in imported and "sqlite_vec" in imported  # the log really lists imports
    assert not imported & {"docling", "torch", "sentence_transformers", "transformers"}
    print(f"stdio server ready in {ready:.2f}s")


# --- PCF validation ------------------------------------------------------------------------------


@pytest.fixture
def pcf_library(tmp_path) -> Path:
    library = tmp_path / "pcf-library"
    import_studio(pcf_app(tmp_path / "app"), library)
    return library


async def test_validate_metadata_checks_pcf_against_the_schema_of_the_product(pcf_library, tmp_path, index_file, embedder):
    async with Client(rules_server_of(pcf_library, index_file, embedder)) as client:

        async def validate(**arguments):
            return payload(await client.call_tool("validate_metadata", arguments))

        assert await validate(content=VALID_PCF, kind="pcf") == {"product": "ExampleCenter", "schema": "pcf.xsd", "valid": True, "errors": []}
        assert await validate(content=INVALID_PCF, kind="pcf", product="ExampleCenter") == {"product": "ExampleCenter", "schema": "pcf.xsd", "valid": False, "errors": PCF_ERRORS}
        assert error_text(await client.call_tool("validate_metadata", {"content": VALID_PCF, "kind": "pcf", "product": "Nowhere"})) == (
            "Error executing tool validate_metadata: no PCF schema imported for product 'Nowhere'; imported products: ExampleCenter"
        )
        import_studio(pcf_app(tmp_path / "other", product="OtherCenter", code="ot", xsd=OTHER_PCF_XSD), pcf_library)
        assert error_text(await client.call_tool("validate_metadata", {"content": VALID_PCF, "kind": "pcf"})) == (
            "Error executing tool validate_metadata: PCF schemas are imported for several products (ExampleCenter, OtherCenter); pass the product"
        )
        other = await validate(content=VALID_PCF, kind="pcf", product="OtherCenter")
        assert (other["product"], other["valid"]) == ("OtherCenter", False)


async def test_validate_metadata_pcf_without_a_pcf_schema_asks_for_an_application_import(studio_library, tmp_path, index_file, embedder):
    empty = tmp_path / "empty-library"
    for library in (empty, studio_library):
        text = error_text(await call(rules_server_of(library, index_file, embedder), "validate_metadata", content=VALID_PCF, kind="pcf"))
        assert text == f"Error executing tool validate_metadata: {mcp_server.MISSING_PCF_SCHEMA.format(library=library)}"
        assert "gwdocs rules import <application directory>" in text
    assert not empty.exists()


async def test_validate_metadata_entity_and_typelist_ignore_the_product(pcf_library, index_file, embedder):
    async with Client(rules_server_of(pcf_library, index_file, embedder)) as client:
        for arguments in ({"content": VALID_TYPELIST, "kind": "typelist"}, {"content": INVALID_ENTITY, "kind": "entity"}):
            plain = await client.call_tool("validate_metadata", arguments)
            named = await client.call_tool("validate_metadata", {**arguments, "product": "Nowhere"})
            assert plain.content[0].text == named.content[0].text
        assert payload(plain) == {"version": "7.7.7", "schema": "datamodel.xsd", "valid": False, "errors": ENTITY_ERRORS}


def test_first_search_without_vectors_loads_the_embedder_once_under_the_lock(tmp_path):
    path = tmp_path / "empty.sqlite"
    open_index(path).close()
    calls = []

    class Traced(FakeEmbedder):
        def embed_query(self, text):
            assert service._embed_lock.locked()
            calls.append(text)
            return super().embed_query(text)

    service = mcp_server.DocsService(path, Traced)
    before = hashlib.sha256(path.read_bytes()).digest()
    with pytest.raises(mcp_server.ToolError, match="^query must not be empty$"):
        service.search_docs("  ")
    assert hashlib.sha256(path.read_bytes()).digest() == before
    assert calls == []
    assert service.search_docs("no vectors")["hits"] == []
    assert calls == ["warm up"]
    service.warm_up()
    assert calls == ["warm up"]


def test_concurrent_searches_run_their_sql_on_separate_connections_without_the_embed_lock(index_file, monkeypatch):
    seen, sql, calls = [], [], []
    connect = mcp_server.connect
    barrier = threading.Barrier(2)
    owner = threading.local()

    class Guard:
        lock = threading.Lock()

        def __enter__(self):
            assert not getattr(owner, "held", False)
            assert self.lock.acquire(timeout=THREAD_WAIT)
            owner.held = True

        def __exit__(self, *args):
            owner.held = False
            self.lock.release()

    class Checked:
        def __init__(self):
            assert owner.held
            self.fake = FakeEmbedder()

        @property
        def dim(self):
            assert owner.held
            return self.fake.dim

        @property
        def model_id(self):
            assert owner.held
            return self.fake.model_id

        def embed_query(self, text):
            assert owner.held
            calls.append(text)
            return self.fake.embed_query(text)

    def traced(path):
        conn = connect(path)
        seen.append(conn)

        def trace(statement):
            sql.append((statement, getattr(owner, "held", False)))
            if "FROM chunks_fts f" in statement:
                try:
                    barrier.wait(THREAD_WAIT)
                except threading.BrokenBarrierError:
                    pass

        conn.set_trace_callback(trace)
        return conn

    service = mcp_server.DocsService(index_file, Checked)
    service._embed_lock = Guard()
    results = {}
    monkeypatch.setattr(mcp_server, "connect", traced)
    queries = ["Camel routes", "allowOverwrite"]
    threads = [start_search(service, query, results) for query in queries]
    for thread in threads:
        thread.join(3 * THREAD_WAIT)
        assert not thread.is_alive()
    assert not barrier.broken
    assert len(seen) == 2 and seen[0] is not seen[1]
    assert sum("FROM chunks_fts f" in statement for statement, _ in sql) == 2
    assert not any(held for _, held in sql)
    assert calls[0] == "warm up" and sorted(calls[1:]) == sorted(queries)
    assert all(results[query]["hits"] for query in queries)


def test_a_failing_query_embedding_releases_the_embed_lock(index_file):
    class FailOnce(FakeEmbedder):
        def embed_query(self, text):
            if text == "reject me":
                raise ValueError("cannot encode")
            return super().embed_query(text)

    service = mcp_server.DocsService(index_file, FailOnce)
    before = hashlib.sha256(index_file.read_bytes()).digest()
    with pytest.raises(ValueError, match="^cannot encode$"):
        service.search_docs("reject me")
    assert hashlib.sha256(index_file.read_bytes()).digest() == before
    assert not service._embed_lock.locked()
    results = {}
    thread = start_search(service, "Camel routes", results)
    thread.join(2 * THREAD_WAIT)
    assert not thread.is_alive()
    assert results["Camel routes"]["hits"]
