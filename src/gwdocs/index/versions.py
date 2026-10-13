"""Version ordering and the derived current/superseded status of each indexed document version."""
import re
import sqlite3

_NUMERIC_RELEASE = re.compile(r"\d+(?:\.\d+)*")


def release_key(release: str | None) -> tuple:
    """Sort key of a release: `2024.11` -> (1, (2024, 11)); missing or non-numeric releases sort lowest."""
    text = (release or "").strip()
    if not _NUMERIC_RELEASE.fullmatch(text):
        return (0, ())
    return (1, tuple(int(part) for part in text.split(".")))


# A version's import time: when its PDF was first ingested (older manifests only carry `ingested_at`).
IMPORTED_AT_SQL = "COALESCE(json_extract(manifest, '$.imported_at'), ingested_at)"


def version_rank(imported_at: str | None, version_key: str = "") -> tuple:
    """Sort key of a version: the last imported one is the newest, whatever its release (key keeps it total)."""
    return (imported_at or "", version_key)


def recompute_statuses(conn: sqlite3.Connection, doc_id: str) -> str | None:
    """Mark the last imported version of `doc_id` current and every other one superseded.

    Call inside the transaction that changed the document's versions; returns the current version key.
    """
    rows = conn.execute(
        f"SELECT version_key, {IMPORTED_AT_SQL} AS imported_at FROM documents WHERE doc_id = ?", (doc_id,)
    ).fetchall()
    if not rows:
        return None
    current = max(rows, key=lambda r: version_rank(r["imported_at"], r["version_key"]))["version_key"]
    conn.execute(
        "UPDATE documents SET status = CASE WHEN version_key = ? THEN 'current' ELSE 'superseded' END WHERE doc_id = ?",
        (current, doc_id),
    )
    return current
