"""Ingestion pipeline version, kept free of heavy imports so light commands can read it."""

# Bump whenever a change to the ingestion code alters its output, so `registry.stale_versions` can
# list the versions to re-ingest from their `source.pdf`.
PIPELINE_VERSION = "2"


def import_time(previous: dict, source_sha256: str, now: str) -> str:
    """When a version was first imported: re-ingesting the same PDF keeps it, so it keeps its place among versions."""
    if previous.get("source_sha256") == source_sha256:
        return previous.get("imported_at") or previous.get("ingested_at") or now
    return now
