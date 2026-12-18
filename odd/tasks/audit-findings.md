# Feature: audit-findings — the eleven code findings of the 2026-12-18 audit

Follow-up to `odd/tasks/maintenance-refresh.md` L5. Branch `fix/audit-findings` off `main` (55f17d2).
Small fixes with tests first; the concurrency change (T5) gets its own commit and an independent verifier.

## Specs
- S1. "uncaught `sqlite3.Error` in the CLI": `gwdocs` on a locked index or a file that is not a database prints `error: ...` on stderr and exits 1 instead of a traceback.
- S2. "connection leak in `open_index`": `open_index` and `connect` close the connection when they fail.
- S3. "no rename retry in `registry._write_atomic`": the replace is retried like the swap renames of `ingest/writer.py` and `rules/store.py` when Windows denies it for a moment.
- S4. "uncached `_template_regex`": each Gosu error template is compiled once.
- S5. "CLI/MCP rules duplication": the metadata and PCF validation against the imported schemas lives once in `gwdocs.rules`; the CLI and MCP messages stay exactly as they are.
- S6. "checker coupling": `studio_checker.py` stops importing private names of `checker.py`.
- S7. "search serialized under `_embed_lock`": the MCP `search_docs` holds the lock only while loading the model and embedding the query, not during the SQL.
- S8. "unbounded `search --limit`" — user: "Rechazar solo menores a 1 (recomendado)": "`--limit 0` o negativo sale con error de uso (exit 2). Sin tope superior: la búsqueda ya devuelve como mucho ~100 candidatos."
- S9. "`include_subsections` default mismatch" — user: "Dejar ambos y documentarlo (recomendado)": "MCP sigue en false (cuida el contexto del agente y ya pagina), CLI sigue en true; solo se documenta la diferencia. No cambia ningún contrato."
- S10. "`InsuranceSuite` product filter in the skill" — user: "Sacarlo de la skill (recomendado)": "Cambio de una línea en `skills/guidewire-docs/SKILL.md`; los productos válidos siguen siendo los que ya existen."
- S11. "stale `spike/eval_long_chunks.py`" — user: "Borrarlo (recomendado)": "Se elimina el archivo; queda una referencia histórica en el log de `odd/tasks/gwdocs-mcp.md`, que anoto como archivo retirado."

## Tasks
- [ ] T1 (S1, S2, S8) worker — `cli.py` catches `sqlite3.Error` and rejects `search --limit` below 1; `index/schema.py` closes on failure. Commit:
- [ ] T2 (S3) worker — one retry helper shared by `registry`, `ingest/writer` and `rules/store`. Commit:
- [ ] T3 (S9, S10, S11) inline — subsections documentation, skill line, spike removal. Commit:
- [ ] T4 (S4, S5, S6) worker, after T1 and T5 — regex cache and rules module boundaries, no behaviour change. Commit:
- [ ] T5 (S7) worker — narrow `_embed_lock` in `DocsService.search_docs`. Risk item 4 (concurrency): own commit, independent verifier. Commit:

## Log
- L1 (user, 2026-12-18): "avancemos con los hallazgos de la auditoría"
- L2 (evidence, 2026-12-18, read-only explorer on 55f17d2): locations. S1 `cli.py:719` (`main` catches `CommandError, KeyError, ValueError, OSError, SearchIndexError`); S2 `index/schema.py:103-125`; S3 `registry.py:49-56`, pattern in `ingest/writer.py:12-25` and `rules/store.py:151-160`; S4 `rules/studio_checker.py:387-395`; S5 `cli.py:504-552` against `mcp_server.py:488-517`; S6 `rules/studio_checker.py:13-21` (`_closing`, `_finding`, `_mask`) and `rules/checker.py:105` (`_product_key` repeated because `rules` must not import SQLite); S7 `mcp_server.py:281-285`; S8 `cli.py:600`, `index/search.py:148` (MCP already clamps to 1-20); S9 `index/retrieve.py:33` and CLI `True`, MCP `False` (`mcp_server.py:309`); S10 `skills/guidewire-docs/SKILL.md:36` against `registry.KNOWN_PRODUCTS`; S11 `spike/eval_long_chunks.py:76-81` reads `chunk_rowid` from the vector table, which format 2 moved to the map table.
- L3 (user answers, 2026-12-18): `search --limit` "Rechazar solo menores a 1 (recomendado)"; subsections "Dejar ambos y documentarlo (recomendado)"; InsuranceSuite "Sacarlo de la skill (recomendado)"; old spike "Borrarlo (recomendado)".
- L4 (decision, 2026-12-18): the context backstop fired, so T1, T2 and T5 go to three writers with disjoint edit surfaces launched together, T4 follows them because it shares `cli.py` and `mcp_server.py`, and the parent keeps T3 and every commit. `--limit` (S8) moved into T1 to keep `cli.py` with one writer.
