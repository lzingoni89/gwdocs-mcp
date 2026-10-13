# Feature: gwdocs-mcp — Guidewire documentation knowledge base (MCP)

Goal: ingest licensed Guidewire PDF documentation (~20 docs, PolicyCenter, Integration Gateway, App Events, ...) into a local, versioned, searchable knowledge base exposed to the agent through an MCP server and a skill, losing as little information as possible.

## Decisions
- Language: Python 3.12 (uv-managed `.venv`), CPU only, everything local (docs are confidential; no external APIs).
- Extraction: hybrid pipeline. Docling for structure/headings/tables; PyMuPDF re-extracts code blocks by Docling bbox (Docling flattens code); PDF TOC for section paths; cover page for product/release/revision.
- Images: option (b) — save real images as files referenced from markdown; drop repeated page decorations (logo on every page).
- Source of truth: markdown + images + manifest per document version under the library dir; the database is a rebuildable index.
- Index: SQLite + FTS5 (exact identifiers) + sqlite-vec (semantic, local embeddings), hybrid ranking (RRF + exact-identifier boost). Default model `BAAI/bge-base-en-v1.5` (CPU-friendly, docs and agent queries are English; `bge-m3` dropped as too heavy without GPU), override with `GWDOCS_EMBED_MODEL`; embeddings cached by content hash.
- Versioning: file hash + product/release/revision; old versions are marked superseded but remain queryable.
- MCP tools: search_docs, get_section, get_page, list_documents, get_image. Ingestion is a CLI, not an MCP tool.

## Probe fixtures (IntegrationGatewayFramework.pdf, 2024.11)
- p55: multi-line-cell table "Optional client settings in build.gradle"
- p37: Camel RouteBuilder Java code block
- p167: App Events Kafka properties
- p13-14: architecture page with a real image

## Tasks
- [x] 1. Scaffold project (git, pyproject, package layout, pytest, config for library dir)
- [x] 2. Ingestion pipeline: PDF -> markdown + images + manifest (hybrid Docling/PyMuPDF, TOC section paths, metadata), with tests on probe pages
- [ ] 3. Full-document ingestion run of the sample PDF, measure time, inspect quality
- [x] 4. Chunking + SQLite index (FTS5 + sqlite-vec + bge-m3) with hybrid search
- [ ] 5. Versioning registry (hash, release/revision, supersede, reindex)
- [ ] 6. CLI: ingest, reindex, list, search
- [ ] 7. MCP server: search_docs, get_section, get_page, list_documents, get_image
- [ ] 8. Skill + MCP registration in Pi
- [ ] 9. End-to-end validation with real questions

## Evidence
- Task 1: `pytest -q` 2 passed; commit be698be.
- Task 2: `pytest -q` with sample PDF 24 passed (17 pass / 7 skip without it); 5 probe pages in ~29s. Cover metadata is on page 2 (parse first 3 pages). Logo detected by embedded-image digest. Review focus: sections.py fuzzy TOC match, extract.py code reordering/merge. Commit a79f913.
- Task 4: `pytest -m "not slow"` 71 passed / 7 skipped; full suite with sample PDF 80 passed (incl. 2 slow real-model tests). Embedding ~1 chunk/s on shared CPU. Review focus: search.py identifier tier, chunking.py table split, retrieve.py traversal guard.
