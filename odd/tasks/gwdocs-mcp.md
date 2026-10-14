# Feature: gwdocs-mcp — Guidewire documentation knowledge base (MCP)

Goal: ingest licensed Guidewire PDF documentation (~20 docs, PolicyCenter, Integration Gateway, App Events, ...) into a local, versioned, searchable knowledge base exposed to the agent through an MCP server and a skill, losing as little information as possible.

## Decisions
- Language: Python 3.12 (uv-managed `.venv`), CPU only, everything local (docs are confidential; no external APIs).
- Extraction: hybrid pipeline. Docling for structure/headings/tables; PyMuPDF re-extracts code blocks by Docling bbox (Docling flattens code); PDF TOC for section paths; cover page for product/release/revision.
- Images: option (b) — save real images as files referenced from markdown; drop repeated page decorations (logo on every page).
- Source of truth: markdown + images + manifest per document version under the library dir; the database is a rebuildable index.
- Index: SQLite + FTS5 (exact identifiers) + sqlite-vec (semantic, local embeddings), hybrid ranking (RRF + exact-identifier boost). Default model `BAAI/bge-base-en-v1.5` (CPU-friendly, docs and agent queries are English; `bge-m3` dropped as too heavy without GPU), override with `GWDOCS_EMBED_MODEL`; embeddings cached by content hash.
- Versioning: file hash + product/release/revision; old versions are marked superseded but remain queryable.
- Current version = last imported (manifest `imported_at`, kept on re-ingest of the same PDF; falls back to `ingested_at`), not the highest release: the Qusar library reports release "Latest", which numeric ordering would have ranked lowest. User decision 2026-10-13: searches always target the last import.
- MCP tools: search_docs, get_section, get_page, list_documents, get_image. Ingestion is a CLI, not an MCP tool.

## Probe fixtures (IntegrationGatewayFramework.pdf, 2024.11)
- p55: multi-line-cell table "Optional client settings in build.gradle"
- p37: Camel RouteBuilder Java code block
- p167: App Events Kafka properties
- p13-14: architecture page with a real image

## Tasks
- [x] 1. Scaffold project (git, pyproject, package layout, pytest, config for library dir)
- [x] 2. Ingestion pipeline: PDF -> markdown + images + manifest (hybrid Docling/PyMuPDF, TOC section paths, metadata), with tests on probe pages
- [x] 3. Full-document ingestion run of the sample PDF, measure time, inspect quality
- [x] 4. Chunking + SQLite index (FTS5 + sqlite-vec + bge-m3) with hybrid search
- [x] 5. Versioning registry (hash, release/revision, supersede, reindex)
- [x] 6. CLI: ingest, reindex, list, search
- [x] 7. MCP server: search_docs, get_section, get_page, list_documents, get_image
- [x] 8. Skill + MCP registration in Pi
- [x] 9. End-to-end validation with real questions
- [x] 10. Persistent product map: `<library>/products.json` (doc_id -> products) as source of truth; precedence explicit `--product` > map > previous manifest; applied after ingest (also `--no-index`) and on every sync to all versions of a doc; `gwdocs products --set` and `ingest --product` record into the map (TDD, registry + CLI + README)
- [x] 11. Seed `library/products.json` from the approved tags, run `gwdocs sync`, verify every version keeps its tags and the MCP product filter still works

## Evidence
- Task 1: `pytest -q` 2 passed; commit be698be.
- Task 2: `pytest -q` with sample PDF 24 passed (17 pass / 7 skip without it); 5 probe pages in ~29s. Cover metadata is on page 2 (parse first 3 pages). Logo detected by embedded-image digest. Review focus: sections.py fuzzy TOC match, extract.py code reordering/merge. Commit a79f913.
- Task 4: `pytest -m "not slow"` 71 passed / 7 skipped; full suite with sample PDF 80 passed (incl. 2 slow real-model tests). Embedding ~1 chunk/s on shared CPU. Review focus: search.py identifier tier, chunking.py table split, retrieve.py traversal guard. Commit c4cc334.
- Task 3: first full run 348 pages in 1042s (shared CPU): 5373 blocks, 61 images, 90 tables, 225/229 TOC entries, 0 U+FFFD. Defects found: 75 code listings split by page breaks, lone `}` fragments, 4 unmatched TOC titles. Fixed (TOC misses 4 -> 1, 'Property source precedence' left unmatched on purpose); quality report moved to `gwdocs.ingest.quality`; chunk page ranges honor `page_end`. `pytest -m "not slow"` 94 passed. Commit 96c31c5. Full re-run with fixes NEVER STARTED (background launch failed silently; no log) — PENDING: re-run full ingest with the current pipeline (now also stores source.pdf + pipeline_version) and check `quality_report` (expect page_continuations ~0, 1 missing TOC title).
- Task 5: `pytest -m "not slow"` 122 passed. source.pdf kept per version, PIPELINE_VERSION="1", products tags, computed current/superseded status by (release, revision, ingested_at), dedup (unchanged/duplicate), sync_library, remove_document_version, stale_versions. Review focus: registry.index_decision, sync_library removal order, writer swap rollback.
- Task 6: `gwdocs` CLI (ingest/sync/list/search/section/page/check/products/remove/stale/reingest-stale/reindex) in src/gwdocs/cli.py; `PIPELINE_VERSION` moved to light `gwdocs.ingest.version` and `gwdocs.ingest.ingest_pdf` resolved lazily so light commands never import Docling/torch (`--help` 0.76s). `pytest -m "not slow"` 140 passed.
- Task 3 re-run (current pipeline): 348 pages in 1063s, 5297 blocks, 61 images, 475 code blocks, page_continuations 0, TOC 228/229. 'Pages without blocks' rose to 43 because long listings (JSON schemas/App Events payload examples, up to p221-241 = 75k chars) are now whole blocks starting on their first page — expected. Watch in task 9: oversized code chunks (embedding sees only the start).
- Task 7: stdio MCP server (`mcp` SDK 2.3 `MCPServer`; FastMCP renamed) with search_docs, get_section (paged, fence-safe), get_page, list_documents, get_image, get_toc; no docling/torch at startup (~1.5s), embedder warm-up thread. `gwdocs-mcp.exe` installed. `pytest -m "not slow"` 162 passed.
- Task 8: full index built with `gwdocs sync`: 1081 chunks in 410s. Registered `gwdocs` in ~/.gentle-shell/agent/mcp.json (backup mcp.json.bak-gwdocs; exposure direct, lazy, HF offline env); `pi mcp list` -> `gwdocs: connected, 6 tools (direct, global)`. Skill `skills/guidewire-docs/SKILL.md` copied to ~/.gentle-shell/agent/skills/guidewire-docs. README added.
- Task 9: `spike/eval_search.py` over 18 real queries (identifiers, natural language, 75k-char App Events payload, one Spanish query; queries kept in gitignored library/eval_queries.json): hit@1 18/18, ~0.07s per warm query (first ~13s model load). `spike/e2e_mcp.py` over real stdio server: connect 1.7s, search, get_section (77k-char section in 5 slices, fences balanced), get_toc, get_page, get_image (png), traversal rejected. Found narrow hits lacked a way up: added `parent` to `get_section` / `parent_section_id` to the MCP tool (RED->GREEN). Fast suite 163 passed; slow suite 2 passed.

- Change 2026-10-13 (current = last imported): RED 3 failing (rank, Latest-vs-2025.03, import_time) -> GREEN; fast suite with GWDOCS_SAMPLE_PDF set 165 passed. Library ingest of C:\gw\docs\Qusar (35 PDFs, 8088 pages) running in background with the previous code; run `gwdocs sync` after it ends to recompute statuses with the new rule.
- Fix 2026-10-13 (swap rename retry): Qusar run lost AppEventsForDevelopers.pdf to `PermissionError [WinError 5]` renaming the fresh `.tmp-` version dir (antivirus/indexer lock); writer now retries swap renames with backoff (0.5..8s). RED 2 -> GREEN; fast suite 153 passed / 13 skipped (sample PDF). The running ingest keeps the old code: re-run `gwdocs ingest C:\gw\docs\Qusar` after it ends to pick up failed PDFs (done ones are skipped), then `gwdocs sync`.

- Library ingest 2026-10-14 (C:\gw\docs\Qusar, 35 PDFs): second run (with swap-retry fix) 18:30 -> 02:04, EXIT 0, 32 indexed + 3 unchanged, no errors in library/logs/ingest-qusar.log; AppEventsForDevelopers.pdf recovered (471 chunks). `gwdocs sync`: 0 indexed, 35 unchanged, 0 errors; 35 versions, all current. MCP `search_docs` spot check ("Gosu enhancement syntax") returns the right Gosu Reference Guide section with code and pages.
- Product tags 2026-10-14 (user-approved mapping), applied with `gwdocs products` to 34 versions, 0 failures, no re-embedding. Platform docs (Gosu, data model, UI, workflow, admin, config params, globalization, archiving, masking, getting-started) = InsuranceSuite PolicyCenter BillingCenter ClaimCenter; + Integration for integrations-plugins-and-web-services, rest-api-framework, rest-api-client-guide; + CloudAPI for cloud-api consumer/developer. PolicyCenter: policycenter-configuration, product-model-guide, submission-intake. BillingCenter / ClaimCenter: their configuration guides. IntegrationGateway: integration-gateway-administration (framework keeps IntegrationGateway AppEvents). AppEvents: app-events; webhooks = AppEvents Integration. Integration GuidewireCloud: overview-of-cloud-integration, integration-data-manager. GuidewireCloud: cloud-standards, observability-guide. GuidewireHub GuidewireCloud: identity federation hub. `gwdocs list` shows no untagged doc; MCP `search_docs` with product=PolicyCenter returns the Gosu Reference Guide, product=AppEvents returns Webhooks.

- Task 10 (2026-10-14): `<library>/products.json` product map in registry (read/write/remember/apply_product_map, shared `_write_atomic`); applied by ingest (also --no-index), sync, reingest-stale; `ingest --product` and `products --set` record into it (`--set` retags all versions of the doc). Malformed map fails up front (ingest/reingest-stale exit 1 before work). RED: import error, then 8 failing; GREEN fast suite 163 passed / 13 skipped. Review focus: cmd_ingest precedence, cmd_products retag of other versions, sync reads map before removal pass.
- Task 11: seeded library/products.json from current manifests (35 docs); `gwdocs sync` 35 unchanged, 0 errors; tags before/after identical, 0 untagged; MCP search product=PolicyCenter returns Product Model Guide.
- Release metadata (2026-10-14): releases left as the PDFs state them (Latest x15, latest x6, 2026.07.0 x10, 2026.07, 2024.11, 2023.02, 1.0; Gosu Reference Guide declares none on its cover). Exact `release` filter would hide most of the library, so per user decision the filter is discouraged instead of changed: MCP INSTRUCTIONS + search_docs `release` description, skill (workflow step 1, tools table, maintenance example, current = last imported, products.json) and README example now steer to `product`/`doc_id`; `release` only with doc_id + include_superseded. Skill re-copied to ~/.gentle-shell/agent/skills/guidewire-docs. Fast suite 163 passed / 13 skipped. Restart Pi to reload MCP instructions.

## Follow-ups (not blocking)
- Oversized code chunks (up to 75k chars) are embedded only by their start; search still found them via FTS in the eval. Revisit if semantic recall on long listings proves weak.
- First search after server start waits for model load (~13s on CPU).
