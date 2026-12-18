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
- [x] T1 (S1, S2, S8) worker — `cli.py` catches `sqlite3.Error` and rejects `search --limit` below 1; `index/schema.py` closes on failure. Commit: 26125d6
- [x] T2 (S3) worker — one retry helper shared by `registry`, `ingest/writer` and `rules/store`. Commit: 43eb4a4
- [x] T3 (S9, S10, S11) inline — subsections documentation, skill line, spike removal. Commit: 3b26166
- [x] T4 (S4, S5, S6) worker, after T1 and T5 — regex cache and rules module boundaries, no behaviour change. Commit: a18a4e9
- [x] T5 (S7) worker — narrow `_embed_lock` in `DocsService.search_docs`. Risk item 4 (concurrency): own commit, independent verifier. Commit: 504625a
- [x] T6 (S7) inline — deterministic lock tests answering R3-001. Commit: this one

## Log
- L1 (user, 2026-12-18): "avancemos con los hallazgos de la auditoría"
- L2 (evidence, 2026-12-18, read-only explorer on 55f17d2): locations. S1 `cli.py:719` (`main` catches `CommandError, KeyError, ValueError, OSError, SearchIndexError`); S2 `index/schema.py:103-125`; S3 `registry.py:49-56`, pattern in `ingest/writer.py:12-25` and `rules/store.py:151-160`; S4 `rules/studio_checker.py:387-395`; S5 `cli.py:504-552` against `mcp_server.py:488-517`; S6 `rules/studio_checker.py:13-21` (`_closing`, `_finding`, `_mask`) and `rules/checker.py:105` (`_product_key` repeated because `rules` must not import SQLite); S7 `mcp_server.py:281-285`; S8 `cli.py:600`, `index/search.py:148` (MCP already clamps to 1-20); S9 `index/retrieve.py:33` and CLI `True`, MCP `False` (`mcp_server.py:309`); S10 `skills/guidewire-docs/SKILL.md:36` against `registry.KNOWN_PRODUCTS`; S11 `spike/eval_long_chunks.py:76-81` reads `chunk_rowid` from the vector table, which format 2 moved to the map table.
- L3 (user answers, 2026-12-18): `search --limit` "Rechazar solo menores a 1 (recomendado)"; subsections "Dejar ambos y documentarlo (recomendado)"; InsuranceSuite "Sacarlo de la skill (recomendado)"; old spike "Borrarlo (recomendado)".
- L4 (decision, 2026-12-18): the context backstop fired, so T1, T2 and T5 go to three writers with disjoint edit surfaces launched together, T4 follows them because it shares `cli.py` and `mcp_server.py`, and the parent keeps T3 and every commit. `--limit` (S8) moved into T1 to keep `cli.py` with one writer.
- L5 (evidence, T1, 26125d6): RED then GREEN for five tests (`--limit 0` and `-1` searched before and now exit 2; a file that is not a database raised `sqlite3.DatabaseError` and now prints `error: ...` with exit 1; `open_index` and `connect` left the connection open). `--limit abc` now prints the new message instead of argparse's `invalid int value`; still exit 2.
- L6 (evidence, T2, 43eb4a4): `src/gwdocs/fsretry.py` holds `RENAME_RETRY_DELAYS` and `retry_on_permission_error`; `registry`, `ingest/writer` and `rules/store` import both, so the existing monkeypatch targets keep working. Two tests through `write_manifest` (retries then succeeds; keeps failing, previous content intact), RED before the change.
- L7 (evidence, T3, 3b26166): README paragraph on the subsections defaults; the skill lists `PolicyCenter`, `BillingCenter`, `ClaimCenter`, `IntegrationGateway`, `AppEvents`; `spike/eval_long_chunks.py` removed and noted in `odd/tasks/gwdocs-mcp.md`. No test applies.
- L8 (evidence, T5, 504625a): `_LockedEmbedder` copies `model_id` and `dim` under the lock and takes it in `embed_query`; `search_docs` releases the lock before `search()`. Three tests; the rule test failed on the old code ("the second search could not embed its query while the first ran its SQL").
- L9 (verification, Risk item 4): independent verifier on 504625a against 43eb4a4, in isolated copies: S7 verified, no race or deadlock; 65 passed; the three new tests 60 of 60 in 20 runs; the rule test fails cleanly on the old code; its own SQLite trace probe saw two searches inside the full-text statements on distinct connections with the lock free. Not verified: the hosted `windows-latest` runner. Observation shared with the native review: `test_concurrent_searches_never_embed_two_queries_at_once` relies on a 50 ms window, so it detects a missing lock only probabilistically.
- L10 (native review, Risk item 4): committed range 43eb4a4..504625a (2 paths, 162 lines), lenses resilience and reliability, lineage `review-abf6508f1260b603`, approved and acknowledged. One non-blocking finding, R3-001 (reliability, SUGGESTION, `tests/test_mcp_server.py:301`): the 50 ms window of L9. Left as later work.
- L11 (evidence, T4, a18a4e9): `functools.cache` on `_template_regex` (RED: 1200 compilations for two lookups over 600 templates, now 600); `rules/source.py` holds `blank`, `mask`, `closing_index`, `make_finding` (bodies AST-equal to 504625a); `rules/validation.py` holds the schema lookup and validation with one error class per missing-schema case, and `cli.PCF_SCHEMA` is gone. Six message cases without a test were pinned on the old code first and still pass. Parent run on the result: `ruff check` clean, `ruff format --check` 68 files, fast suite 498 passed / 14 skipped / 4 deselected, slow suite 2 passed / 2 skipped.
- L12 (slice boundary): the branch holds about 500 authored lines before T4, past the ~400-line slice; the delivery shape is the user's choice when publishing.
- L13 (user answers, 2026-12-18): delivery "Un solo PR (recomendado)"; the 50 ms test "Sí, endurecerlo ahora (recomendado)". T6 added.
- L14 (evidence, T6): three tests from the verifier's probes in `tests/test_mcp_server.py`: the embedder asserts the lock is held on every member while two searches meet inside the full-text statement on separate connections with the lock free; the first search without vectors loads the model once under the lock; a failing embedding releases the lock. With the lock removed from `_LockedEmbedder.embed_query` in the working tree the first one failed 3 of 3 runs; restored, the three pass repeatedly. Fast suite 501 passed / 14 skipped / 4 deselected; `ruff check` and `ruff format --check` clean.
