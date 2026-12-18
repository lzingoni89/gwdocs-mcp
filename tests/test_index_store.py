"""Index, search and retrieval over synthetic version directories with a deterministic fake embedder."""

import hashlib
import json
import math
import re
import sqlite3
from pathlib import Path

import pytest
import sqlite_vec

from gwdocs.index import (
    EmbeddingModelMismatch,
    IndexFormatError,
    SchemaVersionError,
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
    """Hashed bag of words: fast, offline and deterministic; counts and records every embedded text.

    Tokens are whitespace-separated words plus 2 special tokens and, like a real model, a document is
    only read up to `max_tokens`.
    """

    SPECIAL = 2

    def __init__(self, model_id: str = "fake-bow", dim: int = 64, max_tokens: int = 512):
        self.model_id, self.dim, self.max_tokens, self.calls = model_id, dim, max_tokens, 0
        self.inputs: list[str] = []

    def count_tokens(self, text: str) -> int:
        return len(text.split()) + self.SPECIAL

    def split_tokens(self, text: str, size: int, stride: int) -> list[str]:
        words, windows, start = text.split(), [], 0
        while True:
            windows.append(" ".join(words[start : start + size]))
            if start + size >= len(words):
                return windows
            start += stride

    def _vector(self, text: str) -> list[float]:
        vector = [0.0] * self.dim
        for token in re.findall(r"\w+", text.lower()):
            vector[int(hashlib.md5(token.encode()).hexdigest(), 16) % self.dim] += 1.0
        norm = math.sqrt(sum(v * v for v in vector)) or 1.0
        return [v / norm for v in vector] if any(vector) else [1.0] + [0.0] * (self.dim - 1)

    def embed_documents(self, texts):
        self.calls += len(texts)
        self.inputs += texts
        return [self._vector(" ".join(t.split()[: self.max_tokens - self.SPECIAL])) for t in texts]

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
        "doc_id": doc_id,
        "version_id": version_id,
        "release": release,
        "revision": "r1",
        "document_name": name,
        "title": name,
        "source_sha256": "0" * 64,
        "page_count": 10,
        "toc": [],
        "ingested_at": "2026-10-13T00:00:00+00:00",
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
    tables = ["documents", "sections", "blocks", "chunks", "chunk_vectors", "chunk_vector_map", "embedding_cache"]
    result = {t: conn.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in tables}
    result["fts"] = conn.execute("SELECT count(*) FROM chunks_fts WHERE chunks_fts MATCH 'gateway OR events'").fetchone()[0]
    return result


def test_open_index_sets_up_schema(tmp_path: Path):
    conn = open_index(tmp_path / "x" / "index.sqlite")
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert conn.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()[0] == "1"
    assert conn.execute("SELECT value FROM meta WHERE key = 'index_format'").fetchone()[0] == "2"
    conn.close()
    open_index(tmp_path / "x" / "index.sqlite").close()  # reopening an existing index is fine


@pytest.fixture
def opened(monkeypatch) -> list[sqlite3.Connection]:
    connections: list[sqlite3.Connection] = []
    real_connect = sqlite3.connect

    def connect(*args, **kwargs):
        connections.append(real_connect(*args, **kwargs))
        return connections[-1]

    monkeypatch.setattr(sqlite3, "connect", connect)
    return connections


def assert_released(connections: list[sqlite3.Connection], path: Path) -> None:
    assert connections
    for conn in connections:
        with pytest.raises(sqlite3.ProgrammingError, match="closed"):
            conn.execute("SELECT 1")
    path.rename(path.with_name("moved.sqlite"))


def test_open_index_closes_the_connection_when_the_schema_version_is_wrong(tmp_path: Path, opened):
    path = tmp_path / "index.sqlite"
    conn = open_index(path)
    conn.execute("UPDATE meta SET value = '99' WHERE key = 'schema_version'")
    conn.close()
    opened.clear()
    with pytest.raises(SchemaVersionError, match="v99"):
        open_index(path)
    assert_released(opened, path)


def test_connect_closes_the_connection_when_the_file_is_not_a_database(tmp_path: Path, opened):
    path = tmp_path / "index.sqlite"
    path.write_bytes(b"not a database " * 100)
    with pytest.raises(sqlite3.DatabaseError):
        open_index(path)
    assert_released(opened, path)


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
    assert conn.execute("SELECT count(DISTINCT chunk_rowid) FROM chunk_vector_map").fetchone()[0] == remaining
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


# --- compact tables --------------------------------------------------------------------------------

OPS = ("Ops Guide", "Ports")
PADDED_TABLE = "**Ports**\n\n|  Port     |  Use              |\n|-----------|:-----------------:|\n|  8080     |  HTTP   traffic   |"
COMPACT_TABLE = "**Ports**\n\n| Port | Use |\n|---|:---:|\n| 8080 | HTTP traffic |"
PADDED_CODE = "```yaml\nserver:\n    port:     8080\n    |  not   a table  |\n    # ----------\n```"


def test_table_blocks_are_indexed_compact_and_code_is_untouched(tmp_path: Path):
    blocks = [b("heading", "## Ports", OPS, 1), b("table", PADDED_TABLE, OPS, 1), b("code", PADDED_CODE, OPS, 1)]
    version_dir = write_version(tmp_path / "library", "ops-guide", "1_r1", "Ops Guide", "1", blocks)
    on_disk = (version_dir / "blocks.jsonl").read_text(encoding="utf-8")
    conn, embedder = open_index(tmp_path / "index.sqlite"), FakeEmbedder()
    index_version(conn, version_dir, embedder)

    stored = dict(conn.execute("SELECT kind, text FROM blocks WHERE kind != 'heading'").fetchall())
    assert stored == {"table": COMPACT_TABLE, "code": PADDED_CODE}
    (chunk_text,) = [row[0] for row in conn.execute("SELECT text FROM chunks")]
    assert COMPACT_TABLE in chunk_text and PADDED_CODE in chunk_text and PADDED_TABLE not in chunk_text
    assert COMPACT_TABLE in embedder.inputs[0] and PADDED_CODE in embedder.inputs[0]
    sid = conn.execute("SELECT section_id FROM sections").fetchone()[0]
    assert get_section(conn, sid)["markdown"] == f"## Ports\n\n{COMPACT_TABLE}\n\n{PADDED_CODE}"
    assert COMPACT_TABLE in get_page(conn, "ops-guide/1_r1", 1)["markdown"]
    assert search(conn, "HTTP traffic", embedder)[0].text == chunk_text
    assert (version_dir / "blocks.jsonl").read_text(encoding="utf-8") == on_disk  # the library is not rewritten
    conn.close()


# --- windows over long chunks ----------------------------------------------------------------------

ZOO = ("Zoo Guide", "Habitats")
OTHER = ("Zoo Guide", "Feeding")


def zoo_version(root: Path, words: list[str]) -> Path:
    blocks = [
        b("heading", "## Habitats", ZOO, 1),
        b("paragraph", " ".join(words), ZOO, 1),
        b("heading", "## Feeding", OTHER, 2),
        # Shares one word with the long chunk's tail: it outranks that chunk when the tail is never embedded.
        b("paragraph", "Keepers feed the animals twice a day with fresh produce and clean every burrow.", OTHER, 2),
    ]
    return write_version(root, "zoo-guide", "1_r1", "Zoo Guide", "1", blocks)


def long_words(n: int = 200, tail: tuple[str, ...] = (), every: str | None = None) -> list[str]:
    words = [every if every and i % 15 == 0 else f"w{i}" for i in range(n)]
    return words[: n - len(tail)] + list(tail)


class AliasEmbedder(FakeEmbedder):
    """Embeds a query as other words, so a semantic match needs no shared term with the text (no FTS hit)."""

    def __init__(self, aliases: dict[str, str], **kwargs):
        super().__init__(**kwargs)
        self.aliases = aliases

    def embed_query(self, text):
        return self._vector(self.aliases.get(text, text))


def vectors_per_chunk(conn) -> dict[str, int]:
    rows = conn.execute("SELECT c.text, count(*) FROM chunk_vector_map m JOIN chunks c ON c.id = m.chunk_rowid GROUP BY c.id").fetchall()
    return {text: n for text, n in rows}


def test_short_chunk_has_one_vector_and_long_chunk_has_overlapping_windows(tmp_path: Path):
    words = long_words()
    conn, embedder = open_index(tmp_path / "index.sqlite"), FakeEmbedder(max_tokens=60)
    index_version(conn, zoo_version(tmp_path / "library", words), embedder)

    per_chunk = vectors_per_chunk(conn)
    long_text = next(text for text in per_chunk if "w0" in text)
    short_text = next(text for text in per_chunk if "Keepers" in text)
    assert per_chunk[short_text] == 1
    assert per_chunk[long_text] > 1
    assert conn.execute("SELECT count(*) FROM chunk_vectors").fetchone()[0] == sum(per_chunk.values())

    header = "Zoo Guide > Zoo Guide > Habitats\n\n"
    windows = [text for text in embedder.inputs if text.startswith(header)]
    assert len(windows) == per_chunk[long_text]
    assert all(embedder.count_tokens(text) <= embedder.max_tokens for text in windows)
    bodies = [text[len(header) :].split() for text in windows]
    assert bodies[0][:3] == ["##", "Habitats", "w0"] and bodies[-1][-1] == words[-1]
    assert all(later[0] in earlier for earlier, later in zip(bodies, bodies[1:]))  # consecutive windows overlap
    assert set(long_text.split()) == {word for body in bodies for word in body}  # and cover the whole text
    assert embedder.inputs.count(f"Zoo Guide > Zoo Guide > Feeding\n\n{short_text}") == 1  # short input unchanged (cache key)
    conn.close()


def test_search_finds_a_long_chunk_by_its_last_window(tmp_path: Path):
    words = long_words(tail=("quokka", "zebrafish", "burrow"))
    embedder = AliasEmbedder({"where do island marsupials sleep": "quokka zebrafish burrow"}, dim=1024, max_tokens=60)
    conn = open_index(tmp_path / "index.sqlite")
    index_version(conn, zoo_version(tmp_path / "library", words), embedder)

    hits = search(conn, "where do island marsupials sleep", embedder)
    assert hits and hits[0].section_path == list(ZOO) and "quokka" in hits[0].text
    assert [h.chunk_id for h in hits].count(hits[0].chunk_id) == 1
    conn.close()


def test_a_chunk_matched_by_several_windows_counts_once(tmp_path: Path):
    embedder = AliasEmbedder({"marsupial lodging": "kangaroo"}, dim=1024, max_tokens=60)
    conn = open_index(tmp_path / "index.sqlite")
    index_version(conn, zoo_version(tmp_path / "library", long_words(every="kangaroo")), embedder)
    assert max(vectors_per_chunk(conn).values()) > 1

    hits = search(conn, "marsupial lodging", embedder)
    assert hits[0].section_path == list(ZOO)
    assert hits[0].score == pytest.approx(1 / 61)  # best window only: rank 1 in the semantic leg, no lexical hit
    assert len(hits) == len({h.chunk_id for h in hits})
    conn.close()


def test_removing_a_version_removes_all_its_window_vectors(tmp_path: Path, library):
    conn, embedder = open_index(tmp_path / "index.sqlite"), FakeEmbedder(max_tokens=60)
    index_version(conn, library["events"], embedder)
    events = conn.execute("SELECT count(*) FROM chunk_vectors").fetchone()[0]
    index_version(conn, zoo_version(tmp_path / "library", long_words()), embedder)
    assert conn.execute("SELECT count(*) FROM chunk_vectors").fetchone()[0] > events + 2

    assert remove_version(conn, "zoo-guide/1_r1")
    assert conn.execute("SELECT count(*) FROM chunk_vectors").fetchone()[0] == events
    assert conn.execute("SELECT count(*) FROM chunk_vector_map").fetchone()[0] == events
    conn.close()


def test_rebuild_vectors_embeds_windows_too(tmp_path: Path):
    conn, embedder = open_index(tmp_path / "index.sqlite"), FakeEmbedder(max_tokens=60)
    index_version(conn, zoo_version(tmp_path / "library", long_words()), embedder)
    before = vectors_per_chunk(conn)
    other = FakeEmbedder(model_id="fake-other", dim=32, max_tokens=60)
    assert rebuild_vectors(conn, other) == 2
    assert vectors_per_chunk(conn) == before
    assert conn.execute("SELECT count(*) FROM chunk_vectors").fetchone()[0] == sum(before.values())
    conn.close()


# --- index format ----------------------------------------------------------------------------------


def downgrade_to_format_1(conn) -> None:
    """Lay an index out as format 1 did: one vector per chunk keyed by the chunk id, no `index_format`."""
    dim = int(conn.execute("SELECT value FROM meta WHERE key = 'embed_dim'").fetchone()[0])
    conn.execute("DROP TABLE IF EXISTS chunk_vector_map")
    conn.execute("DROP TABLE IF EXISTS chunk_vectors")
    conn.execute(f"CREATE VIRTUAL TABLE chunk_vectors USING vec0(chunk_rowid INTEGER PRIMARY KEY, embedding float[{dim}] distance_metric=cosine)")
    vector = sqlite_vec.serialize_float32([1.0] + [0.0] * (dim - 1))
    for (rowid,) in conn.execute("SELECT id FROM chunks").fetchall():
        conn.execute("INSERT INTO chunk_vectors(chunk_rowid, embedding) VALUES (?, ?)", (rowid, vector))
    conn.execute("DELETE FROM meta WHERE key = 'index_format'")


def test_an_old_format_index_is_refused_with_a_reindex_hint(index, library, tmp_path: Path):
    conn, embedder = index
    downgrade_to_format_1(conn)
    conn.close()
    conn = open_index(tmp_path / "index.sqlite")  # reopening does not relabel it as the new format
    attempts = [
        lambda: search(conn, "allowOverwrite", embedder),
        lambda: index_version(conn, library["ig"], embedder),
        lambda: rebuild_vectors(conn, embedder),
        lambda: remove_version(conn, "app-events/2025.03_r1"),
    ]
    for attempt in attempts:
        with pytest.raises(IndexFormatError, match="gwdocs reindex"):
            attempt()
    assert conn.execute("SELECT count(*) FROM documents").fetchone()[0] == 2
    conn.close()
