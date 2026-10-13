"""Version ordering and the derived current/superseded status of each indexed document version."""
import re
import sqlite3
from datetime import date

_NUMERIC_RELEASE = re.compile(r"\d+(?:\.\d+)*")


def release_key(release: str | None) -> tuple:
    """Sort key of a release: `2024.11` -> (1, (2024, 11)); missing or non-numeric releases sort lowest."""
    text = (release or "").strip()
    if not _NUMERIC_RELEASE.fullmatch(text):
        return (0, ())
    return (1, tuple(int(part) for part in text.split(".")))


def _iso_date(text: str | None) -> str:
    try:
        return date.fromisoformat(text).isoformat() if text else ""
    except ValueError:
        return ""


def version_rank(release: str | None, revision: str | None, ingested_at: str | None, version_key: str = "") -> tuple:
    """Sort key of a version: release, then ISO revision date, then ingestion time (key keeps it total)."""
    return (release_key(release), _iso_date(revision), ingested_at or "", version_key)


def recompute_statuses(conn: sqlite3.Connection, doc_id: str) -> str | None:
    """Mark the highest-ranked version of `doc_id` current and every other one superseded.

    Call inside the transaction that changed the document's versions; returns the current version key.
    """
    rows = conn.execute("SELECT version_key, release, revision, ingested_at FROM documents WHERE doc_id = ?", (doc_id,)).fetchall()
    if not rows:
        return None
    current = max(rows, key=lambda r: version_rank(r["release"], r["revision"], r["ingested_at"], r["version_key"]))["version_key"]
    conn.execute(
        "UPDATE documents SET status = CASE WHEN version_key = ? THEN 'current' ELSE 'superseded' END WHERE doc_id = ?",
        (current, doc_id),
    )
    return current
