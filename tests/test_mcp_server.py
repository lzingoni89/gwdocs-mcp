"""MCP server over a temporary index with synthetic versions and a fake embedder, plus a stdio smoke test."""
import base64
import hashlib
import json
import os
import sys
import time
from pathlib import Path

import anyio
import pytest
from mcp import Client
from mcp.client.stdio import StdioServerParameters, stdio_client
from test_index_store import FakeEmbedder, b, downgrade_to_format_1

from gwdocs import mcp_server
from gwdocs.index import open_index
from gwdocs.registry import register_version

pytestmark = pytest.mark.anyio

DOC = "integration-guide"
TITLE = "Integration Guide"
ROOT, BUILD, ADVANCED, ROUTES = (TITLE,), (TITLE, "Build settings"), (TITLE, "Build settings", "Advanced"), (TITLE, "Camel routes")
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
# A fenced listing with blank lines inside: a naive "cut at the last blank line" would split it.
ROUTE_CODE = "```java\npublic class Routes extends RouteBuilder {\n\n    public void configure() {\n\n" + "        from(\"direct:a\").to(\"direct:b\");\n\n" * 12 + "    }\n}\n```"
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
        "doc_id": DOC, "version_id": version_dir.name, "release": release, "revision": "2026-01-01",
        "document_name": TITLE, "title": TITLE, "source_sha256": hashlib.sha256(release.encode()).hexdigest(),
        "page_count": 3, "pages_converted": [1, 2, 3], "toc": TOC, "pipeline_version": "1",
        "products": ["IntegrationGateway"], "ingested_at": "2026-10-13T00:00:00+00:00",
    }
    (version_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (version_dir / "blocks.jsonl").write_text("".join(json.dumps(x) + "\n" for x in blocks(release)), encoding="utf-8")
    return version_dir


KEY = f"{DOC}/2024.11_2026-01-01"
OLD_KEY = f"{DOC}/2023.10_2026-01-01"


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
        tools = {tool.name: tool for tool in (await client.list_tools()).tools}
    assert set(tools) == {"search_docs", "get_section", "get_page", "list_documents", "get_image", "get_toc"}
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


# --- search_docs ---------------------------------------------------------------------------------

async def test_search_docs_returns_compact_hits_with_truncated_text(server):
    data = payload(await call(server, "search_docs", query="allowOverwrite"))
    first = data["hits"][0]
    assert set(first) >= {"rank", "score", "document_name", "doc_id", "release", "version_key", "section_id",
                          "section_path", "pages", "text", "truncated"}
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


@pytest.mark.parametrize("image_path", ["../../../index.sqlite", "..\\2023.10_2026-01-01\\images\\p1_1.png", "C:/Windows/win.ini",
                                        "/etc/passwd", "secret.txt", "manifest.json", "images/missing.png"])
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
    assert names == {"search_docs", "get_section", "get_page", "list_documents", "get_image", "get_toc"}
    assert [d["version_key"] for d in docs] == [KEY, OLD_KEY]
    imported = {line.rsplit("|", 1)[-1].strip().split(".")[0] for line in errlog_path.read_text(encoding="utf-8").splitlines()
                if line.startswith("import time:")}
    assert "mcp" in imported and "sqlite_vec" in imported  # the log really lists imports
    assert not imported & {"docling", "torch", "sentence_transformers", "transformers"}
    print(f"stdio server ready in {ready:.2f}s")
