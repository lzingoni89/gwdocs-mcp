"""Ingestion pipeline version, kept free of heavy imports so light commands can read it."""

# Bump whenever a change to the ingestion code alters its output, so `registry.stale_versions` can
# list the versions to re-ingest from their `source.pdf`.
PIPELINE_VERSION = "1"
