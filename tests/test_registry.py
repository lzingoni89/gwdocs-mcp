"""Version registry: release ordering, current/superseded, dedup, products and library sync."""

import hashlib
import json
import os
import shutil
from pathlib import Path

import pytest
from test_index_store import FakeEmbedder, b, downgrade_to_format_1

from gwdocs.index import IndexFormatError, list_documents, open_index, resolve_image, search
from gwdocs.index.store import upgrade_index
from gwdocs.index.versions import release_key, version_rank
from gwdocs.registry import (
    apply_product_map,
    normalize_products,
    read_manifest,
    read_product_map,
    register_version,
    remember_products,
    remove_document_version,
    scan_library,
    set_products,
    stale_versions,
    sync_library,
    write_manifest,
)

DOC = "billing-guide"


def make_version(
    root: Path,
    release: str,
    revision: str = "2026-01-01",
    *,
    doc_id: str = DOC,
    sha: str | None = None,
    pipeline: str | None = "1",
    text: str = "Invoices are grouped into billing plans.",
    **extra,
) -> Path:
    version_dir = root / doc_id / f"{release}_{revision}"
    version_dir.mkdir(parents=True)
    path = ("Billing Guide",)
    blocks = [b("heading", "# Billing Guide", path, 1), b("paragraph", f"{text} Release {release}.", path, 1)]
    for i, block in enumerate(blocks):
        block["id"] = f"p1-{i}"
    manifest = {
        "doc_id": doc_id,
        "version_id": version_dir.name,
        "release": release,
        "revision": revision,
        "document_name": "Billing Guide",
        "title": "Billing Guide",
        "source_sha256": sha or hashlib.sha256(f"{doc_id}/{release}/{revision}".encode()).hexdigest(),
        "page_count": 1,
        "pages_converted": [1],
        "toc": [],
        "ingested_at": "2026-10-13T00:00:00+00:00",
        **extra,
    }
    if pipeline is not None:
        manifest["pipeline_version"] = pipeline
    (version_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (version_dir / "blocks.jsonl").write_text("".join(json.dumps(x) + "\n" for x in blocks), encoding="utf-8")
    return version_dir


def statuses(conn) -> dict[str, str]:
    return {row[0]: row[1] for row in conn.execute("SELECT version_key, status FROM documents")}


@pytest.fixture
def conn(tmp_path: Path):
    conn = open_index(tmp_path / "index.sqlite")
    yield conn
    conn.close()


@pytest.fixture
def root(tmp_path: Path) -> Path:
    return tmp_path / "library"


# --- pure ordering -------------------------------------------------------------------------------


def test_release_key_is_numeric_and_non_numeric_sorts_lowest():
    assert release_key("2024.11") == (1, (2024, 11))
    assert release_key(" 2025.03 ") == (1, (2025, 3))
    releases = ["2024.11", "Innsbruck", "2024.2", None, "2023.10", "2024.11.1"]
    assert sorted(releases, key=release_key)[2:] == ["2023.10", "2024.2", "2024.11", "2024.11.1"]
    assert release_key("Innsbruck") < release_key("1") and release_key(None) < release_key("1")


def test_version_rank_orders_by_import_time_only():
    first = version_rank("2026-10-13T00:00:00+00:00", "doc/2025.03_2026-01-01")
    later = version_rank("2026-10-14T00:00:00+00:00", "doc/Latest_2024-01-01")
    assert first < later  # release and revision play no part
    assert version_rank(None, "doc/a") < first  # an unknown import time sorts lowest
    assert version_rank("2026-10-13T00:00:00+00:00", "doc/a") < version_rank("2026-10-13T00:00:00+00:00", "doc/b")


# --- current vs superseded -----------------------------------------------------------------------


def test_last_imported_version_is_current_whatever_its_release(conn, root):
    embedder = FakeEmbedder()
    numbered = make_version(root, "2025.03", imported_at="2026-10-13T00:00:00+00:00")
    latest = make_version(root, "Latest", "2024-06-04", imported_at="2026-10-14T00:00:00+00:00")
    assert register_version(conn, numbered, embedder)["status"] == "indexed"
    assert register_version(conn, latest, embedder)["status"] == "indexed"
    assert statuses(conn) == {f"{DOC}/2025.03_2026-01-01": "superseded", f"{DOC}/Latest_2024-06-04": "current"}
    hits = search(conn, "billing plans", embedder)
    assert hits and {h.release for h in hits} == {"Latest"}
    assert {h.release for h in search(conn, "billing plans", embedder, include_superseded=True)} == {"2025.03", "Latest"}
    assert [d["release"] for d in list_documents(conn)] == ["Latest", "2025.03"]  # newest import first


def test_import_time_falls_back_to_ingested_at(conn, root):
    embedder = FakeEmbedder()
    register_version(conn, make_version(root, "2025.03", ingested_at="2026-10-14T00:00:00+00:00"), embedder)
    register_version(conn, make_version(root, "2024.11", ingested_at="2026-10-13T00:00:00+00:00"), embedder)
    assert statuses(conn)[f"{DOC}/2025.03_2026-01-01"] == "current"


def test_removing_the_current_version_promotes_the_next(conn, root):
    embedder = FakeEmbedder()
    for day, release in enumerate(("2023.10", "2024.11", "2025.03"), start=10):
        register_version(conn, make_version(root, release, imported_at=f"2026-10-{day}T00:00:00+00:00"), embedder)
    assert statuses(conn)[f"{DOC}/2025.03_2026-01-01"] == "current"
    result = remove_document_version(conn, root, f"{DOC}/2025.03_2026-01-01")
    assert result["removed_from_index"] and not result["deleted_files"]
    assert (root / DOC / "2025.03_2026-01-01").is_dir()
    assert statuses(conn) == {f"{DOC}/2024.11_2026-01-01": "current", f"{DOC}/2023.10_2026-01-01": "superseded"}


def test_other_documents_are_not_affected(conn, root):
    embedder = FakeEmbedder()
    register_version(conn, make_version(root, "2024.11", doc_id="other-doc"), embedder)
    register_version(conn, make_version(root, "2025.03"), embedder)
    assert set(statuses(conn).values()) == {"current"}


# --- dedup ---------------------------------------------------------------------------------------


def test_unchanged_reindex_does_not_call_the_embedder(conn, root):
    embedder = FakeEmbedder()
    version = make_version(root, "2024.11")
    assert register_version(conn, version, embedder)["status"] == "indexed"
    calls = embedder.calls
    assert register_version(conn, version, embedder)["status"] == "unchanged"
    assert embedder.calls == calls
    assert register_version(conn, version, embedder, force=True)["status"] == "reindexed"


def test_new_pipeline_version_or_pages_reindex(conn, root):
    embedder = FakeEmbedder()
    version = make_version(root, "2024.11")
    register_version(conn, version, embedder)
    manifest_path = version / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["pipeline_version"] = "2"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    assert register_version(conn, version, embedder)["status"] == "reindexed"
    # A full ingest replacing a partial one keeps the same PDF hash but must be indexed again.
    manifest["pages_converted"] = [1, 2]
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    assert register_version(conn, version, embedder)["status"] == "reindexed"


def test_same_pdf_under_another_key_is_reported_as_duplicate(conn, root):
    embedder = FakeEmbedder()
    first = make_version(root, "2024.11", sha="a" * 64)
    copy = make_version(root, "2024.11", sha="a" * 64, doc_id="billing-guide-copy")
    register_version(conn, first, embedder)
    calls = embedder.calls
    result = register_version(conn, copy, embedder)
    assert result["status"] == "duplicate" and result["duplicate_of"] == f"{DOC}/2024.11_2026-01-01"
    assert embedder.calls == calls
    assert "billing-guide-copy/2024.11_2026-01-01" not in statuses(conn)
    assert register_version(conn, copy, embedder, force=True)["status"] == "indexed"
    assert "billing-guide-copy/2024.11_2026-01-01" in statuses(conn)


# --- products ------------------------------------------------------------------------------------


def test_normalize_products():
    raw = [" policycenter ", "Integration Gateway", "PolicyCenter", "app-events", "", "My  Custom   Tag", "my custom tag"]
    assert normalize_products(raw) == ["PolicyCenter", "IntegrationGateway", "AppEvents", "My Custom Tag"]
    assert normalize_products(None) == []
    assert normalize_products(["BILLINGCENTER", "Claim Center"]) == ["BillingCenter", "ClaimCenter"]


def test_set_products_is_reflected_after_reindex(conn, root):
    embedder = FakeEmbedder()
    version = make_version(root, "2024.11", products=["PolicyCenter"])
    register_version(conn, version, embedder)
    assert set_products(version, ["billing center", "IntegrationGateway"]) == ["BillingCenter", "IntegrationGateway"]
    manifest = json.loads((version / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["products"] == ["BillingCenter", "IntegrationGateway"] and manifest["release"] == "2024.11"
    assert not [p.name for p in version.iterdir() if p.name.startswith(".")]  # no temp file left behind
    calls = embedder.calls
    assert register_version(conn, version, embedder)["status"] == "unchanged"
    assert embedder.calls == calls
    [doc] = list_documents(conn)
    assert doc["products"] == ["BillingCenter", "IntegrationGateway"]
    assert search(conn, "billing plans", embedder, product="BillingCenter")
    assert search(conn, "billing plans", embedder, product="PolicyCenter") == []
    set_products(version, [])
    register_version(conn, version, embedder)
    assert list_documents(conn)[0]["products"] == []


def test_product_map_round_trip_normalizes_and_removes(root):
    assert read_product_map(root) == {}  # no products.json yet
    assert remember_products(root, DOC, ["policy center", "Kafka", "PolicyCenter"]) == ["PolicyCenter", "Kafka"]
    remember_products(root, "another-doc", ["claim center"])
    text = (root / "products.json").read_text(encoding="utf-8")
    assert list(json.loads(text)) == ["another-doc", DOC]  # sorted keys
    assert read_product_map(root) == {DOC: ["PolicyCenter", "Kafka"], "another-doc": ["ClaimCenter"]}
    assert remember_products(root, DOC, [""]) == []
    assert read_product_map(root) == {"another-doc": ["ClaimCenter"]}
    assert [p.name for p in root.iterdir()] == ["products.json"]  # no temp file left behind
    # Hand edits are normalized on read.
    (root / "products.json").write_text(json.dumps({DOC: ["billing center"]}), encoding="utf-8")
    assert read_product_map(root) == {DOC: ["BillingCenter"]}


@pytest.mark.parametrize("text", ["{not json", '["PolicyCenter"]', '{"billing-guide": "PolicyCenter"}'])
def test_invalid_product_map_raises_with_its_path(conn, root, text):
    make_version(root, "2024.11")
    (root / "products.json").write_text(text, encoding="utf-8")
    with pytest.raises(ValueError, match="products.json"):
        read_product_map(root)
    with pytest.raises(ValueError, match="products.json"):
        sync_library(conn, root, FakeEmbedder())
    assert statuses(conn) == {}


def test_apply_product_map_retags_only_mapped_docs(root):
    version = make_version(root, "2024.11", products=["ClaimCenter"])
    assert apply_product_map(root, version) is False  # not in the map: manifest tags kept
    assert read_manifest(version)["products"] == ["ClaimCenter"]
    remember_products(root, DOC, ["PolicyCenter"])
    assert apply_product_map(root, version) is True
    assert read_manifest(version)["products"] == ["PolicyCenter"]
    assert apply_product_map(root, version) is False  # already up to date


def test_sync_applies_the_product_map_to_every_version(conn, root):
    embedder = FakeEmbedder()
    make_version(root, "2024.11", products=["ClaimCenter"])
    make_version(root, "2024.11", doc_id="other-doc", products=["ClaimCenter"])
    sync_library(conn, root, embedder)
    (root / "products.json").write_text(json.dumps({DOC: ["policy center"]}), encoding="utf-8")
    make_version(root, "2025.03")  # a new version of a mapped doc starts untagged
    calls = embedder.calls
    report = sync_library(conn, root, embedder)
    assert report["indexed"] == [f"{DOC}/2025.03_2026-01-01"] and report["errors"] == []
    assert embedder.calls - calls == 1  # retagging does not re-embed
    products = {d["version_key"]: d["products"] for d in list_documents(conn)}
    assert products == {
        f"{DOC}/2024.11_2026-01-01": ["PolicyCenter"],
        f"{DOC}/2025.03_2026-01-01": ["PolicyCenter"],
        "other-doc/2024.11_2026-01-01": ["ClaimCenter"],
    }
    assert {h.release for h in search(conn, "billing plans", embedder, product="PolicyCenter")} == {"2025.03"}


# --- library operations --------------------------------------------------------------------------


def test_scan_library_skips_temp_dirs_and_dirs_without_manifest(root):
    real = make_version(root, "2024.11")
    make_version(root, "2025.03").rename(root / DOC / ".2025.03_2026-01-01.tmp-abc123")
    (root / DOC / "empty").mkdir()
    (root / "index.sqlite").write_bytes(b"")
    assert scan_library(root) == [real]
    assert scan_library(root / "missing") == []


def test_sync_library_picks_up_new_dirs_and_drops_deleted_ones(conn, root):
    embedder = FakeEmbedder()
    old = make_version(root, "2024.11")
    report = sync_library(conn, root, embedder)
    assert report["indexed"] == [f"{DOC}/2024.11_2026-01-01"] and report["removed"] == []
    make_version(root, "2025.03")
    calls = embedder.calls
    report = sync_library(conn, root, embedder)
    assert report["indexed"] == [f"{DOC}/2025.03_2026-01-01"]
    assert report["unchanged"] == [f"{DOC}/2024.11_2026-01-01"]
    assert embedder.calls - calls == 1  # only the new version's single chunk
    assert statuses(conn)[f"{DOC}/2024.11_2026-01-01"] == "superseded"
    shutil.rmtree(root / DOC / "2025.03_2026-01-01")
    report = sync_library(conn, root, embedder)
    assert report["removed"] == [f"{DOC}/2025.03_2026-01-01"]
    assert statuses(conn) == {f"{DOC}/2024.11_2026-01-01": "current"}
    assert old.is_dir()


def test_sync_library_reports_broken_versions_and_continues(conn, root):
    good = make_version(root, "2024.11")
    broken = make_version(root, "2025.03")
    (broken / "blocks.jsonl").unlink()
    report = sync_library(conn, root, FakeEmbedder())
    assert report["indexed"] == [f"{DOC}/2024.11_2026-01-01"]
    assert [e["path"] for e in report["errors"]] == [str(broken)]
    assert good.is_dir()


@pytest.mark.parametrize(
    "key",
    ["", "..", "../outside", f"{DOC}/../../outside", "C:/Windows", "/etc/passwd", DOC, f"{DOC}/a/b", f"{DOC}/.."],
)
def test_remove_document_version_rejects_traversal(conn, root, tmp_path, key):
    make_version(root, "2024.11")
    (tmp_path / "outside").mkdir()
    with pytest.raises(ValueError):
        remove_document_version(conn, root, key, delete_files=True)
    assert (tmp_path / "outside").is_dir() and (root / DOC / "2024.11_2026-01-01").is_dir()


def test_remove_document_version_deletes_files_only_when_asked(conn, root):
    embedder = FakeEmbedder()
    version = make_version(root, "2024.11")
    register_version(conn, version, embedder)
    result = remove_document_version(conn, root, f"{DOC}/2024.11_2026-01-01", delete_files=True)
    assert result == {"version_key": f"{DOC}/2024.11_2026-01-01", "removed_from_index": True, "deleted_files": True}
    assert not version.exists() and root.is_dir()
    assert statuses(conn) == {}
    result = remove_document_version(conn, root, f"{DOC}/2024.11_2026-01-01", delete_files=True)
    assert result["removed_from_index"] is False and result["deleted_files"] is False


def test_stale_versions_flags_old_or_missing_pipeline_version(root):
    current = make_version(root, "2025.03", pipeline="7")
    old = make_version(root, "2024.11", pipeline="6")
    legacy = make_version(root, "2023.10", pipeline=None)
    (old / "source.pdf").write_bytes(b"%PDF-1.7 fake")
    stale = {item["version_key"]: item for item in stale_versions(root, pipeline_version="7")}
    assert set(stale) == {f"{DOC}/2024.11_2026-01-01", f"{DOC}/2023.10_2026-01-01"}
    assert stale[f"{DOC}/2024.11_2026-01-01"]["pipeline_version"] == "6"
    assert stale[f"{DOC}/2024.11_2026-01-01"]["source_pdf"] == old / "source.pdf"
    assert stale[f"{DOC}/2023.10_2026-01-01"]["pipeline_version"] is None
    assert stale[f"{DOC}/2023.10_2026-01-01"]["source_pdf"] is None
    assert stale[f"{DOC}/2023.10_2026-01-01"]["version_dir"] == legacy
    assert current.is_dir()


def test_stale_versions_defaults_to_the_pipeline_constant(root):
    from gwdocs.ingest.pipeline import PIPELINE_VERSION

    make_version(root, "2025.03", pipeline=PIPELINE_VERSION)
    make_version(root, "2024.11", pipeline=PIPELINE_VERSION + "-old")
    assert [s["version_key"] for s in stale_versions(root)] == [f"{DOC}/2024.11_2026-01-01"]


def test_list_documents_reports_registry_fields(conn, root):
    embedder = FakeEmbedder()
    register_version(conn, make_version(root, "2024.11", products=["ClaimCenter"]), embedder)
    register_version(conn, make_version(root, "2025.03", pipeline="2"), embedder)
    docs = list_documents(conn)
    assert [(d["release"], d["status"]) for d in docs] == [("2025.03", "current"), ("2024.11", "superseded")]
    old = docs[1]
    assert old["products"] == ["ClaimCenter"]
    assert old["revision"] == "2026-01-01" and old["pipeline_version"] == "1" and old["chunks"] > 0
    assert docs[0]["pipeline_version"] == "2"


# --- index format --------------------------------------------------------------------------------


def test_a_forced_sync_upgrades_an_old_format_index_keeping_the_embedding_cache(conn, root):
    embedder = FakeEmbedder()
    for release in ("2024.11", "2025.03"):
        register_version(conn, make_version(root, release), embedder)
    cache = {row[0] for row in conn.execute("SELECT key FROM embedding_cache")}
    downgrade_to_format_1(conn)
    with pytest.raises(IndexFormatError, match="gwdocs reindex"):
        register_version(conn, root / DOC / "2024.11_2026-01-01", embedder)
    with pytest.raises(IndexFormatError, match="gwdocs reindex"):
        sync_library(conn, root, embedder)

    calls = embedder.calls
    report = sync_library(conn, root, embedder, force=True)
    assert len(report["reindexed"]) == 2 and not report["errors"]
    assert embedder.calls == calls  # every vector came from the kept embedding cache
    assert cache <= {row[0] for row in conn.execute("SELECT key FROM embedding_cache")}
    assert conn.execute("SELECT value FROM meta WHERE key = 'index_format'").fetchone()[0] == "2"
    chunks = conn.execute("SELECT count(*) FROM chunks").fetchone()[0]
    assert conn.execute("SELECT count(*) FROM chunk_vector_map").fetchone()[0] == chunks
    assert search(conn, "billing plans", embedder)
    assert sync_library(conn, root, embedder)["unchanged"]  # a plain sync works again


def test_an_interrupted_upgrade_keeps_asking_for_a_reindex(conn, root):
    embedder = FakeEmbedder()
    register_version(conn, make_version(root, "2024.11"), embedder)
    downgrade_to_format_1(conn)
    assert upgrade_index(conn, embedder)  # new vector storage, versions not re-indexed yet
    with pytest.raises(IndexFormatError, match="gwdocs reindex"):
        search(conn, "billing plans", embedder)
    with pytest.raises(IndexFormatError, match="gwdocs reindex"):
        sync_library(conn, root, embedder)
    assert sync_library(conn, root, embedder, force=True)["reindexed"]
    assert search(conn, "billing plans", embedder)
    assert not upgrade_index(conn, embedder)


def test_an_upgrade_finishes_once_every_indexed_version_is_reindexed(conn, root):
    embedder = FakeEmbedder()
    register_version(conn, make_version(root, "2024.11"), embedder)
    indexed_then_broken = make_version(root, "2025.03")
    register_version(conn, indexed_then_broken, embedder)
    downgrade_to_format_1(conn)
    (indexed_then_broken / "blocks.jsonl").rename(root / "blocks.jsonl.bak")
    assert sync_library(conn, root, embedder, force=True)["errors"]
    with pytest.raises(IndexFormatError, match="did not finish"):  # 2025.03 still has format 1 rows
        search(conn, "billing plans", embedder)

    remove_document_version(conn, root, f"{DOC}/2025.03_2026-01-01")
    never_indexed = make_version(root, "2026.01")
    (never_indexed / "blocks.jsonl").unlink()
    report = sync_library(conn, root, embedder, force=True)
    assert report["errors"] and report["reindexed"] == [f"{DOC}/2024.11_2026-01-01"]
    assert search(conn, "billing plans", embedder)  # a folder that never was indexed does not block it


def stored_path(conn, key: str) -> str:
    return conn.execute("SELECT path FROM documents WHERE version_key = ?", (key,)).fetchone()[0]


def test_version_path_is_stored_relative_to_the_index_directory(conn, root):
    make_version(root, "2024.11")
    register_version(conn, root / DOC / "2024.11_2026-01-01", FakeEmbedder())
    assert stored_path(conn, f"{DOC}/2024.11_2026-01-01") == f"library/{DOC}/2024.11_2026-01-01"


@pytest.mark.parametrize(
    "foreign",
    [
        "C:\\gw\\elsewhere\\library\\billing-guide\\2024.11_2026-01-01",
        "/mnt/c/gw/elsewhere/library/billing-guide/2024.11_2026-01-01",
    ],
)
def test_sync_keeps_and_heals_versions_indexed_under_another_absolute_path(conn, root, foreign):
    key = f"{DOC}/2024.11_2026-01-01"
    embedder = FakeEmbedder()
    make_version(root, "2024.11")
    sync_library(conn, root, embedder)
    conn.execute("UPDATE documents SET path = ? WHERE version_key = ?", (foreign, key))
    calls = embedder.calls
    report = sync_library(conn, root, embedder)
    assert report["removed"] == [] and report["unchanged"] == [key] and report["errors"] == []
    assert embedder.calls == calls
    assert stored_path(conn, key) == f"library/{key}"


def test_resolve_image_finds_a_version_indexed_under_another_absolute_path(conn, root):
    key = f"{DOC}/2024.11_2026-01-01"
    version_dir = make_version(root, "2024.11")
    (version_dir / "images").mkdir()
    (version_dir / "images" / "p1_1.png").write_bytes(b"png")
    register_version(conn, version_dir, FakeEmbedder())
    conn.execute("UPDATE documents SET path = ? WHERE version_key = ?", ("C:\\gw\\elsewhere\\library\\billing-guide\\2024.11_2026-01-01", key))
    assert resolve_image(conn, key, "images/p1_1.png") == (version_dir / "images" / "p1_1.png").resolve()


def test_sync_library_reports_a_model_mismatch_per_version_and_continues(conn, root):
    old, new = f"{DOC}/2024.11_2026-01-01", f"{DOC}/2025.03_2026-01-01"
    make_version(root, "2024.11")
    sync_library(conn, root, FakeEmbedder())
    added = make_version(root, "2025.03")
    report = sync_library(conn, root, FakeEmbedder(model_id="another-model"))
    assert report["unchanged"] == [old] and report["indexed"] == []
    assert [e["path"] for e in report["errors"]] == [str(added)]
    assert report["errors"][0]["error"].startswith("EmbeddingModelMismatch: ")
    assert statuses(conn) == {old: "current"}
    assert new not in statuses(conn)


def test_sync_library_reports_a_database_error_per_version_and_continues(conn, root):
    good = f"{DOC}/2024.11_2026-01-01"
    make_version(root, "2024.11")
    broken = make_version(root, "2025.03")
    blocks = [json.loads(line) for line in (broken / "blocks.jsonl").read_text(encoding="utf-8").splitlines()]
    blocks[1]["kind"] = None
    (broken / "blocks.jsonl").write_text("".join(json.dumps(x) + "\n" for x in blocks), encoding="utf-8")
    report = sync_library(conn, root, FakeEmbedder())
    assert report["indexed"] == [good]
    assert [e["path"] for e in report["errors"]] == [str(broken)]
    assert report["errors"][0]["error"].startswith("IntegrityError: ")
    assert statuses(conn) == {good: "current"}


# --- atomic writes -------------------------------------------------------------------------------


def test_write_manifest_retries_a_replace_denied_for_a_moment(root, monkeypatch):
    """Antivirus or search indexers briefly lock freshly written files on Windows."""
    import gwdocs.registry as registry

    version = make_version(root, "2024.11")
    replace, failures = os.replace, []

    def flaky_replace(src, dest):
        if len(failures) < 2:
            failures.append(Path(src).name)
            raise PermissionError("[WinError 5] Access is denied")
        return replace(src, dest)

    assert registry.RENAME_RETRY_DELAYS == (0.5, 1, 2, 4, 8)
    monkeypatch.setattr(os, "replace", flaky_replace)
    monkeypatch.setattr(registry, "RENAME_RETRY_DELAYS", (0, 0, 0))
    write_manifest(version, {**read_manifest(version), "products": ["PolicyCenter"]})
    assert len(failures) == 2
    assert read_manifest(version)["products"] == ["PolicyCenter"]
    assert not [p.name for p in version.iterdir() if p.name.startswith(".")]


def test_write_manifest_raises_when_the_replace_stays_denied(root, monkeypatch):
    import gwdocs.registry as registry

    version = make_version(root, "2024.11")
    before = (version / "manifest.json").read_text(encoding="utf-8")
    attempts = []

    def denied_replace(src, dest):
        attempts.append(Path(src).name)
        raise PermissionError("[WinError 5] Access is denied")

    monkeypatch.setattr(os, "replace", denied_replace)
    monkeypatch.setattr(registry, "RENAME_RETRY_DELAYS", (0, 0))
    with pytest.raises(PermissionError):
        write_manifest(version, {**read_manifest(version), "products": ["PolicyCenter"]})
    assert len(attempts) == 3
    assert (version / "manifest.json").read_text(encoding="utf-8") == before
    assert not [p.name for p in version.iterdir() if p.name.startswith(".")]
