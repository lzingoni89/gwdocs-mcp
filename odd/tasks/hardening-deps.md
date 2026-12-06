# Feature: hardening-deps — portable index paths, resilient sync, tooling, dependency refresh

Follow-up to `odd/tasks/gwdocs-mcp.md` after a read-only audit (2026-12-06). Branch `feat/hardening-deps`.
Order matters: fixes first, then the safety net (lockfile, lint, ranking regression test), then upgrades and the reranker trial.

## Specs
- S1. "Primero las rutas relativas (1)": "`index/store.py:170` guarda `str(version_dir)` y `registry.py:189-192` borra del índice toda versión cuyo `manifest.json` no exista en esa ruta. Un índice creado como `C:\gw\...` y sincronizado desde WSL (`/mnt/c/...`) descartaría las 35 versiones y las volvería a indexar; `get_image` falla por lo mismo. El arreglo es guardar la ruta relativa a la biblioteca."
- S2. "junto con el manejo de errores del sync (2)": "`registry.py:197` solo captura `OSError`, `ValueError` y `KeyError`. Un `sqlite3.Error` o un `EmbeddingModelMismatch` cortan el sync en vez de quedar en `report["errors"]`."
- S3. "Después lockfile más `ruff`": "no hay `uv.lock`, y las dependencias no tienen tope superior salvo `mcp`. Las versiones de hoy no son reproducibles." / "no hay `ruff`, `mypy` ni workflow configurados."
- S4. "y el eval como test de regresión": "`spike/eval_search.py` como test de regresión de ranking, para que cambios de librería o de ranking no degraden el hit@1 sin que te enteres."
- S5. "recién ahí actualizaría docling y pymupdf": "docling 2.138.0 -> 2.156.0", "pymupdf 1.28.2 -> 2.2 ... hay que leer el changelog antes de subir, porque la re-extracción de código por bbox depende de él", "subirlo puede cambiar la extracción, así que conviene incrementar `PIPELINE_VERSION` y comparar con el PDF de muestra antes de reingestar todo."
- S6. "y probaría el reranker": "Reranker cross-encoder sobre los candidatos fusionados (`search.py:121-144`). Ataca los casos flojos que ya anotaste en los follow-ups, donde un hit encontrado por una sola pata queda penalizado por RRF."

## Tasks
- [x] T1 (S1) inline — store version paths relative to the index directory; resolve legacy/foreign absolute paths; sync heals them. Commit: bcb658d
- [x] T2 (S2) inline — sync reports per-version index failures and keeps going. Commit: bcb658d
- [x] T3 (S3) inline — `uv.lock` at the installed versions, upper bounds, `ruff` config and clean run. Commit: 650a0ba
- [x] T4 (S4) inline — ranking regression test over the local eval queries (skipped without library data). Commit: (this commit)
- [ ] T5 (S5) inline — upgrade docling and pymupdf after changelog review and sample-PDF comparison. Commit:
- [ ] T6 (S6) inline — cross-encoder reranker trial measured with both evals; keep only if it helps. Commit:

## Log
- L1 (user, 2026-12-06): "qué podemos mejorar de este proyecto? ya sea actualización de alguna librería, correcciones o agregar nuevas funcionalidades"
- L2 (user, 2026-12-06, after the audit report and its "Por dónde empezaría" order): "avancemos con esos pasos que me recomiendas"
- L3 (evidence, T1+T2): RED 4 failing (stored path, heal x2, resolve_image) then 2 failing (EmbeddingModelMismatch, IntegrityError) -> GREEN; fast suite 186 passed / 13 skipped (T1), registry+CLI 64 passed after T2. Read-only check of the real index from WSL: 35 versions stored as `C:\gw\gwdocs-mcp\library\...`; old logic finds 0 version dirs, new logic 35, healed value `app-events/latest_2026-09-29`. The real index is not rewritten yet: the next `gwdocs sync` does it, and the MCP server must be restarted afterwards (the running process still has the old resolver).
- L4 (evidence, T3): `uv lock` constrained to `uv pip freeze` of the venv, then re-locked without the constraints: 151 packages, docling 2.138.0, pymupdf 1.28.2, torch 2.14.1 kept. `uv sync --extra dev --dry-run` against the venv would only add ruff and drop 5 orphans (pymupdf4llm, pymupdf-layout, onnxruntime, flatbuffers, protobuf); not run because the MCP server holds the venv. ruff 0.17.6: 29 findings -> 8 safe fixes, B905/E741 ignored, E402 ignored under spike/; `All checks passed!`. Fast suite 188 passed / 13 skipped. uv lives at `C:\Users\Flecha\AppData\Roaming\Python\Python314\Scripts\uv.exe` (`py -m uv`), not on the WSL PATH; WSL git has no identity, commits go through `git.exe`.
- L5 (evidence, T4): `tests/test_search_regression.py` (marker `slow`) on the real index: 1 passed in 74.8s, all 18 queries at rank 1 (also proves search works on the not-yet-healed index); with an empty GWDOCS_HOME it skips.
- L6 (research, T5): PyMuPDF 2.x exists (2.0 on 2026-10-19; 2.2 latest) and now hard-depends on pymupdf-layout, pymupdf4llm, onnxruntime, networkx; no listed API break for our calls, MuPDF 1.28.2 -> 1.28.6. Decision: hold at `<2` (no feature we use, heavier install). Docling 2.139-2.156 changes reading order, hyphen handling, U+FFFD for unmapped glyphs and table text; APIs we call are not reported as moved. It is a re-ingest candidate, so compare extraction on sample pages in a second venv before deciding.
