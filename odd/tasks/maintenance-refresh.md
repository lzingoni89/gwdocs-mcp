# Feature: maintenance-refresh — low-risk patches, formatter, CI, cleanup, docling and torch/transformers refresh

Follow-up to `odd/tasks/hardening-deps.md` after a read-only audit (2026-12-18). Branch `chore/maintenance-refresh`.
The MCP server of the running session holds `.venv`, so every upgrade is validated in `.venv-next` and `.venv` is synced by the user afterwards.

## Specs
- S1. "primero CI más los parches de bajo riesgo": "Sin CI: no hay `.github/`. Un workflow con `ruff check` y la suite rápida alcanzaría, porque los tests no necesitan los PDFs licenciados."; "pytest, ruff, numpy, pydantic | — | parches | Bajo riesgo."; "lxml | 6.1.3 | 6.2.1 | Menor; lo cubren los tests de validación XSD."
- S2. "`ruff format --check` marca 53 de 63 archivos. ¿Qué hacemos con el formateador?" — "Adoptarlo (recomendado)": "Un commit mecánico aparte que reformatea todo, y el CI lo exige de ahí en más."
- S3. "después la limpieza": "¿Borro `library/index-v1.sqlite` (copia de rollback del índice v1, 330 MB, más sus -shm/-wal)?" — "Borrarla".
- S4. "¿Borro `.venv-next` (venv de prueba de docling 2.156, ya incorporado al lock)? Lo volvería a crear para comparar docling 2.159." — "Reutilizarla (recomendado)": "La actualizo a docling 2.159 para la comparación y la borro al terminar esa tarea."
- S5. "y recién ahí docling y torch/transformers con sus comparaciones": "docling | 2.156.0 | 2.159.1 | Cambia la extracción, así que habría que comparar páginas de muestra como la vez pasada."; "torch | 2.14.1 | 2.16.0 | Junto con transformers, conviene validarlo con el test de regresión de ranking."; "transformers | 5.19.0 | 5.27.1 | Ídem."
- S6. "pymupdf | 1.28.2 | 2.3 | Lo frenamos en `<2` a propósito (instalación más pesada, nada que usemos); sigo sin ver motivo para subir."

## Tasks
- [x] T1 (S1) inline — `uv.lock`: pytest, ruff, numpy, pydantic and lxml at their latest; fast suite and `ruff check` under `.venv-next`. Commit: 8945643
- [x] T2 (S2) inline — adopt `ruff format` over the whole repository in one mechanical commit; README. Commit: 4773b7f
- [ ] T3 (S1, S2) inline — GitHub Actions workflow: `ruff check`, `ruff format --check`, fast suite. Commit:
- [ ] T4 (S3) inline — delete `library/index-v1.sqlite` and its `-shm`/`-wal`. Commit: n/a (library is gitignored)
- [ ] T5 (S5, S6) inline — docling 2.156.0 -> 2.159.1 in `uv.lock` after the sample-page comparison in `.venv-next`; pymupdf stays `<2`. Commit:
- [ ] T6 (S5, S4) inline — torch and transformers at their latest in `uv.lock`, validated with the ranking regression test; then delete `.venv-next`. Commit:

## Log
- L1 (user, 2026-12-18): "Hola! de este proyecto, que podemos actualizar, corregir o mejorar?"
- L2 (user, 2026-12-18, after the audit report and its recommended order "primero CI más los parches de bajo riesgo, después la limpieza, y recién ahí docling y torch/transformers con sus comparaciones"): "perfecto, avancemos en ese orden"
- L3 (user answers, 2026-12-18): formatter "Adoptarlo (recomendado)"; `library/index-v1.sqlite` "Borrarla"; `.venv-next` "Reutilizarla (recomendado)".
- L4 (decision, 2026-12-18): order inside S1-S2 is patches, formatter, CI, so the workflow never lands red on format. `.venv-next` is also the validation venv of T1 and T6, so it is deleted after T6 instead of after T5.
- L5 (evidence, 2026-12-18, read-only code audit by an explorer): 11 findings outside this feature's scope (uncaught `sqlite3.Error` in the CLI, stale `spike/eval_long_chunks.py`, no rename retry in `registry._write_atomic`, CLI/MCP rules duplication, checker coupling, unbounded `search --limit`, search serialized under `_embed_lock`, uncached `_template_regex`, `InsuranceSuite` product filter in the skill, connection leak in `open_index`, `include_subsections` default mismatch). Reported to the user; not part of these tasks.
- L6 (evidence, T1): `py -m uv lock --upgrade-package` for the five packages: lxml 6.1.3 -> 6.2.1, numpy 2.5.4 -> 2.5.5, pydantic 2.14.1 -> 2.14.4 (pydantic-core 2.50.1 -> 2.50.5), pytest 9.1.1 -> 9.2.0, ruff 0.17.6 -> 0.17.8; nothing else moved. Under `.venv-next` synced to the lock: `ruff check` clean, fast suite 470 passed / 14 skipped / 3 deselected.
- L7 (evidence, T2): `ruff format` 0.17.8 reformatted 53 files (1631 insertions, 938 deletions), 11 left unchanged; `ruff check` clean, `ruff format --check` clean, fast suite 470 passed / 14 skipped. The commit is listed in `.git-blame-ignore-revs`.
- L8 (evidence, T3): `.github/workflows/ci.yml` on `windows-latest` (the platform the project runs on; PyPI torch is CPU-only there): `uv sync --extra dev --locked`, `ruff check`, `ruff format --check`, `pytest -m "not slow"`. `actions/checkout@v7`; `astral-sh/setup-uv@v10.4.2` pinned to the full tag because the project publishes no floating `v10` tag. The YAML parses and `uv lock --check` exits 0; the workflow itself has not run: it runs for the first time when the branch is pushed, which is the user's decision. Risk: item 5 (CI), additive only.
