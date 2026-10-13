"""Index, search and retrieval over synthetic version directories with a deterministic fake embedder."""
import hashlib
import json
import math
import re
from pathlib import Path

import pytest

from gwdocs.index import (
    EmbeddingModelMismatch,
    get_page,
    get_section,
    index_version,
    list_documents,
    open_index,
    rebuild_vectors,
    remove_version,
    resolve_image,
    search,
)

IG = "Integration Gateway Framework"


class FakeEmbedder:
    """Hashed bag of words: fast, offline and deterministic; counts every embedded text."""

    def __init__(self, model_id: str = "fake-bow", dim: int = 64):
        self.model_id, self.dim, self.calls = model_id, dim, 0

    def _vector(self, text: str) -> list[float]:
        vector = [0.0] * self.dim
        for token in re.findall(r"\w+", text.lower()):
            vector[int(hashlib.md5(token.encode()).hexdigest(), 16) % self.dim] += 1.0
        norm = math.sqrt(sum(v * v for v in vector)) or 1.0
        return [v / norm for v in vector] if any(vector) else [1.0] + [0.0] * (self.dim - 1)

    def embed_documents(self, texts):
        self.calls += len(texts)
        return [self._vector(t) for t in texts]

    def embed_query(self, text):
        return self._vector(text)


def b(kind, text, path, page):
    return {"id": None, "kind": kind, "page": page, "section_path": list(path), "text": text, "bbox": [0, 0, 1, 1]}


SETTINGS_TABLE = (
    "**Optional client settings in build.gradle**\n\n| Setting | Description |\n|---|---|\n"
    "| allowOverwrite(true) | Enables or disables overwriting of previously generated code |\n"
    "| specCopy(true) | Saves a local copy of the OpenAPI spec |"
)
SPEC_COPY_CODE = "```groovy\next {\n    ig.rest.global.spec_copy = true\n}\n```"


def ig_blocks() -> list[dict]:
    root, build, adv, routes = (IG,), (IG, "Build settings"), (IG, "Build settings", "Advanced"), (IG, "Camel routes")
    return [
        b("heading", f"# {IG}", root, 1),
        b("paragraph", "The framework hosts integrations as Apache Camel applications.", root, 1),
        b("heading", "## Build settings", build, 2),
        b("paragraph", "Configure the REST client plugin in the build.gradle file.", build, 2),
        b("table", SETTINGS_TABLE, build, 2),
        b("image", "![Plugin layout](images/p2_1.png)", build, 2),
        b("heading", "### Advanced", adv, 3),
        b("paragraph", "Global settings apply to every generated client.", adv, 3),
        b("code", SPEC_COPY_CODE, adv, 3),
        b("heading", "## Camel routes", routes, 4),
        b(
            "paragraph",
            "Overwrite generated code carefully. The global rest settings for ig spec copy control the spec "
            "copy behaviour and overwriting of generated code for the rest global ig library.",
            routes,
            4,
        ),
        b("code", "```java\npublic class MyRoute extends RouteBuilder {\n    public void configure() {}\n}\n```", routes, 4),
        # Decoy: matches the spec_copy identifier as a phrase and by vector, but never verbatim.
        b("heading", "## Notes", (IG, "Notes"), 5),
        b("paragraph", "ig rest global spec_copy: ig rest global spec_copy notes.", (IG, "Notes"), 5),
    ]


def write_version(root: Path, doc_id: str, version_id: str, name: str, release: str, blocks: list[dict], **extra) -> Path:
    version_dir = root / doc_id / version_id
    (version_dir / "images").mkdir(parents=True)
    for i, block in enumerate(blocks):
        block["id"] = f"p{block['page']}-{i}"
    manifest = {
        "doc_id": doc_id, "version_id": version_id, "release": release, "revision": "r1", "document_name": name,
        "title": name, "source_sha256": "0" * 64, "page_count": 10, "toc": [], "ingested_at": "2026-10-13T00:00:00+00:00",
        **extra,
    }
    (version_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (version_dir / "blocks.jsonl").write_text("".join(json.dumps(x) + "\n" for x in blocks), encoding="utf-8")
    (version_dir / "images" / "p2_1.png").write_bytes(b"\x89PNG fake")
    return version_dir


@pytest.fixture
def library(tmp_path: Path) -> dict:
    root = tmp_path / "library"
    ig = write_version(root, "integration-gateway-framework", "2024.11_r1", IG, "2024.11", ig_blocks())
    events_blocks = [
        b("heading", "# App Events", ("App Events",), 1),
        b("paragraph", "Kafka properties configure how App Events publishes messages to Camel routes.", ("App Events",), 1),
    ]
    events = write_version(root, "app-events", "2025.03_r1", "App Events", "2025.03", events_blocks, products=["PolicyCenter"])
    return {"root": root, "ig": ig, "events": events}


@pytest.fixture
def index(tmp_path: Path, library):
    conn = open_index(tmp_path / "index.sqlite")
    embedder = FakeEmbedder()
    index_version(conn, library["ig"], embedder)
    index_version(conn, library["events"], embedder)
    yield conn, embedder
    conn.close()


def counts(conn) -> dict:
    tables = ["documents", "sections", "blocks", "chunks", "chunk_vectors", "embedding_cache"]
    result = {t: conn.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in tables}
    result["fts"] = conn.execute("SELECT count(*) FROM chunks_fts WHERE chunks_fts MATCH 'gateway OR events'").fetchone()[0]
    return result


def test_open_index_sets_up_schema(tmp_path: Path):
    conn = open_index(tmp_path / "x" / "index.sqlite")
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert conn.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()[0] == "1"
    conn.close()
    open_index(tmp_path / "x" / "index.sqlite").close()  # reopening an existing index is fine


@pytest.mark.parametrize("query", ["allowOverwrite", "ig.rest.global.spec_copy"])
def test_identifier_query_ranks_the_defining_chunk_first(index, query):
    conn, embedder = index
    hits = search(conn, query, embedder)
    assert query in hits[0].text
    assert hits[0].document_name == IG


def test_identifier_ranking_beats_a_semantically_closer_decoy(index):
    conn, embedder = index
    hits = search(conn, "ig.rest.global.spec_copy", embedder)
    decoy = next(h for h in hits if h.section_path == [IG, "Notes"])
    assert hits[0].section_path == [IG, "Build settings", "Advanced"]
    assert hits.index(decoy) > 0


def test_hit_fields(index):
    conn, embedder = index
    hit = search(conn, "allowOverwrite", embedder)[0]
    assert hit.version_key == "integration-gateway-framework/2024.11_r1"
    assert hit.release == "2024.11"
    assert hit.section_path == [IG, "Build settings"]
    assert (hit.page_start, hit.page_end) == (2, 2)
    assert "![Plugin layout](images/p2_1.png)" in hit.text
    assert hit.score > 0


def test_prose_query_falls_back_to_or_and_finds_both_documents(index):
    conn, embedder = index
    hits = search(conn, "kafka camel routebuilder", embedder)
    assert {h.document_name for h in hits} == {IG, "App Events"}


def test_filters_apply_to_both_legs(index):
    conn, embedder = index
    query = "Camel routes"
    assert {h.document_name for h in search(conn, query, embedder, doc_id="app-events")} == {"App Events"}
    assert {h.release for h in search(conn, query, embedder, release="2024.11")} == {"2024.11"}
    assert {h.document_name for h in search(conn, query, embedder, product="PolicyCenter")} == {"App Events"}
    assert search(conn, query, embedder, product="BillingCenter") == []


def test_superseded_versions_are_hidden_unless_requested(index):
    conn, embedder = index
    conn.execute("UPDATE documents SET status = 'superseded' WHERE doc_id = 'app-events'")
    assert all(h.document_name == IG for h in search(conn, "Kafka App Events", embedder))
    assert any(h.document_name == "App Events" for h in search(conn, "Kafka App Events", embedder, include_superseded=True))


def test_reindex_is_idempotent_and_uses_the_embedding_cache(index, library):
    conn, embedder = index
    before, calls = counts(conn), embedder.calls
    chunk_ids = [r[0] for r in conn.execute("SELECT chunk_id FROM chunks ORDER BY chunk_id")]
    stats = index_version(conn, library["ig"], embedder)
    assert counts(conn) == before
    assert embedder.calls == calls
    assert stats["embedded"] == 0 and stats["cached"] == stats["chunks"] > 0
    assert [r[0] for r in conn.execute("SELECT chunk_id FROM chunks ORDER BY chunk_id")] == chunk_ids
    assert search(conn, "allowOverwrite", embedder)[0].section_path == [IG, "Build settings"]


def test_reindex_recomputes_status(index, library):
    conn, embedder = index
    # Status is derived from the versions of a document, so a stale manual flag is corrected.
    conn.execute("UPDATE documents SET status = 'superseded' WHERE doc_id = 'app-events'")
    index_version(conn, library["events"], embedder)
    assert conn.execute("SELECT status FROM documents WHERE doc_id = 'app-events'").fetchone()[0] == "current"


def test_remove_version_deletes_every_row(index):
    conn, embedder = index
    assert remove_version(conn, "app-events/2025.03_r1")
    assert not remove_version(conn, "app-events/2025.03_r1")
    remaining = conn.execute("SELECT count(*) FROM chunks").fetchone()[0]
    assert conn.execute("SELECT count(*) FROM chunk_vectors").fetchone()[0] == remaining
    assert conn.execute("SELECT count(*) FROM chunks_fts WHERE chunks_fts MATCH 'kafka'").fetchone()[0] == 0
    assert conn.execute("SELECT count(*) FROM sections WHERE version_key LIKE 'app-events/%'").fetchone()[0] == 0
    assert all(h.document_name == IG for h in search(conn, "Kafka App Events", embedder))


def test_model_change_is_detected_and_rebuild_fixes_it(index, library):
    conn, _ = index
    other = FakeEmbedder(model_id="fake-other", dim=32)
    with pytest.raises(EmbeddingModelMismatch, match="fake-bow"):
        search(conn, "allowOverwrite", other)
    with pytest.raises(EmbeddingModelMismatch):
        index_version(conn, library["ig"], other)
    assert rebuild_vectors(conn, other) == conn.execute("SELECT count(*) FROM chunks").fetchone()[0]
    assert search(conn, "allowOverwrite", other)[0].section_path == [IG, "Build settings"]


def test_get_section_with_and_without_subsections(index):
    conn, embedder = index
    hit = search(conn, "allowOverwrite", embedder)[0]
    full = get_section(conn, hit.section_id)
    assert full["path"] == [IG, "Build settings"]
    assert full["markdown"].startswith("## Build settings\n\nConfigure the REST client plugin")
    assert SETTINGS_TABLE in full["markdown"] and SPEC_COPY_CODE in full["markdown"]
    assert (full["page_start"], full["page_end"]) == (2, 3)
    assert [c["title"] for c in full["children"]] == ["Advanced"]
    own = get_section(conn, hit.section_id, include_subsections=False)
    assert SPEC_COPY_CODE not in own["markdown"] and own["page_end"] == 2
    with pytest.raises(KeyError):
        get_section(conn, "nope")


def test_root_section_children_are_direct_only(index):
    conn, _ = index
    sid = conn.execute("SELECT section_id FROM sections WHERE depth = 1 AND title = ?", (IG,)).fetchone()[0]
    assert [c["title"] for c in get_section(conn, sid)["children"]] == ["Build settings", "Camel routes", "Notes"]


def test_section_reports_its_nearest_parent(index):
    conn, _ = index
    root = conn.execute("SELECT section_id FROM sections WHERE depth = 1 AND title = ?", (IG,)).fetchone()[0]
    build = get_section(conn, root)["children"][0]
    parent = get_section(conn, build["section_id"])["parent"]
    assert (parent["section_id"], parent["title"]) == (root, IG)
    assert get_section(conn, root)["parent"] is None


def test_get_page_rebuilds_markdown_with_section_markers(index):
    conn, _ = index
    page = get_page(conn, "integration-gateway-framework/2024.11_r1", 2)
    assert page["markdown"].startswith(f"<!-- section: {IG} > Build settings -->\n\n## Build settings")
    assert SETTINGS_TABLE in page["markdown"]
    assert [s["path"] for s in page["sections"]] == [[IG, "Build settings"]]
    assert get_page(conn, "integration-gateway-framework/2024.11_r1", 99)["markdown"] == ""
    with pytest.raises(KeyError):
        get_page(conn, "missing/v", 1)


def test_list_documents(index):
    conn, _ = index
    docs = {d["doc_id"]: d for d in list_documents(conn)}
    assert set(docs) == {"integration-gateway-framework", "app-events"}
    assert docs["app-events"]["products"] == ["PolicyCenter"]
    assert docs["integration-gateway-framework"]["products"] == []
    assert docs["integration-gateway-framework"]["status"] == "current"
    assert docs["integration-gateway-framework"]["chunks"] > 0
    assert docs["integration-gateway-framework"]["page_count"] == 10


def test_resolve_image(index, library, tmp_path: Path):
    conn, _ = index
    key = "integration-gateway-framework/2024.11_r1"
    assert resolve_image(conn, key, "images/p2_1.png") == (library["ig"] / "images" / "p2_1.png").resolve()
    (tmp_path / "secret.txt").write_text("x")
    for rel in ["../../../secret.txt", "manifest.json/../../x", "C:/Windows/win.ini"]:
        with pytest.raises(ValueError):
            resolve_image(conn, key, rel)
    with pytest.raises(FileNotFoundError):
        resolve_image(conn, key, "images/missing.png")
    with pytest.raises(KeyError):
        resolve_image(conn, "missing/v", "images/p2_1.png")
