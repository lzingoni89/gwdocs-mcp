# gwdocs — Guidewire documentation knowledge base

Local, versioned, searchable copy of the licensed Guidewire documentation (exported as PDF), exposed to
coding agents through an MCP server and the `guidewire-docs` skill. Everything runs locally; no document
content leaves the machine.

## How it works

```
PDF ──ingest──▶ library/<doc_id>/<version_id>/     ──sync──▶ library/index.sqlite ──▶ MCP server
               document.md, blocks.jsonl, images/,            FTS5 + sqlite-vec          (gwdocs-mcp)
               manifest.json, source.pdf                      hybrid search
```

- **Ingest** (`gwdocs.ingest`): Docling for structure and tables, PyMuPDF re-extraction for code blocks,
  PDF outline for section paths, cover page for release/revision. Real images are saved and referenced;
  repeated page decorations are dropped. The original PDF is kept as `source.pdf`.
- **Index** (`gwdocs.index`): section-aware chunks, BM25 + local embeddings (`BAAI/bge-base-en-v1.5`,
  override with `GWDOCS_EMBED_MODEL`) fused with RRF and an exact-identifier boost. Embeddings are cached
  by content, so re-ingesting a new revision only embeds what changed. Tables are stored with their
  markdown padding collapsed (library files are untouched); a chunk longer than the model's 512 tokens is
  embedded as overlapping windows, and search ranks it by its best window.
- **Versions** (`gwdocs.registry`): one `current` version per document: the last imported one, whatever its
  release (re-ingesting the same PDF keeps its place); older versions stay queryable as `superseded`.

The library and index are gitignored: they contain licensed content and can be rebuilt from the PDFs.

## Setup

```bash
py -m pip install --user uv
py -m uv sync --extra dev          # creates .venv with the exact versions pinned in uv.lock
```

Dependencies are pinned in `uv.lock`. To move to newer versions, run `py -m uv lock --upgrade-package <name>`,
re-run the tests and the search evaluation, and commit the lockfile. Lint with `.venv/Scripts/ruff.exe check`.

## Usage

```bash
.venv/Scripts/gwdocs.exe ingest "<pdf-or-folder>" --product PolicyCenter   # add/update documents (indexes too)
.venv/Scripts/gwdocs.exe list
.venv/Scripts/gwdocs.exe search "allowOverwrite" --product IntegrationGateway
.venv/Scripts/gwdocs.exe check <doc_id>/<version_id>                     # extraction quality report
.venv/Scripts/gwdocs.exe --help                                          # sync, products, remove, stale, ...
```

Product tags belong to a document, not a version: `library/products.json` maps each `doc_id` to its
products (`{"<doc_id>": ["PolicyCenter", ...]}`), so new versions of a tagged document stay tagged.
`ingest --product` and `products <doc_id>/<version_id> --set` record into it (`--set` retags every
version of the document); otherwise the map wins over a version's own tags, and documents not in the
map keep theirs. After editing the file by hand, run `gwdocs sync` to retag all versions (no re-embedding).

Ingestion runs on CPU: expect about 3 s per page; indexing about 2–3 chunks per second.

After upgrading gwdocs, run `gwdocs reindex` if search (or the MCP server) reports an older index format:
it rebuilds the index from the library in place, reusing cached embeddings; no PDF is converted again.

## Cloud Assurance rules

Each release of the Guidewire Cloud Assurances IntelliJ plugin is imported as a versioned, data-only ruleset:

```bash
.venv/Scripts/gwdocs.exe rules import "CloudAssurancesPlugin-Java-<version>.zip"
.venv/Scripts/gwdocs.exe rules list            # --json for details
```

The import reads the plugin's resource files (`plugin.xml`, inspection descriptions, message bundle,
`nameValue.properties`, inspection profiles) and the string constants of a few class files (no bytecode is
decompiled), and writes `library/rules/<language>/<version>/ruleset.json` plus a copy of the zip as
`source.zip`: the rules (level, title, `message` and `messages` variants, patterns such as `classes`,
`method_regex` and `guard_regexes`), the other rule names of the bundle as reference rules, the internal
API map (`internal_api`: replacement and level per class or member) and the plugin's other lists as
`settings` (allowed Camel logger and router, disallowed REST handler imports, mock packages and classes).
Anything it could not find or recognise is listed as a warning.

When Guidewire ships a new plugin release, import it the same way: the last imported ruleset of each
language is the current one, and re-importing a version replaces it. Rulesets are licensed content, so they
live in the gitignored library and the repository holds no rule data.

## Agent integration

MCP server entry (Pi: `~/.gentle-shell/agent/mcp.json` or `~/.pi/agent/mcp.json`):

```json
"gwdocs": {
  "command": "C:/gw/gwdocs-mcp/.venv/Scripts/gwdocs-mcp.exe",
  "env": { "GWDOCS_HOME": "C:/gw/gwdocs-mcp/library", "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1" },
  "lifecycle": "lazy", "exposure": "direct", "timeout": 120
}
```

Tools: `search_docs`, `get_section`, `get_page`, `get_toc`, `list_documents`, `get_image`.
Copy `skills/guidewire-docs/` into the agent's skills directory so the agent consults the docs on any
Guidewire task. `HF_HUB_OFFLINE=1` keeps the cached embedding model from calling Hugging Face.

## Tests

```bash
GWDOCS_SAMPLE_PDF="<path to a Guidewire PDF>" .venv/Scripts/python.exe -m pytest -q -m "not slow"
```

Tests needing the licensed sample PDF skip when `GWDOCS_SAMPLE_PDF` is unset.

`tests/test_search_regression.py` (marker `slow`) checks the ranking against the real library: every query in
`library/eval_queries.json` (`[{"query", "expect", "max_rank"?}]`, gitignored) must find its expected section or
text at rank 1. Run it after changing ranking code or upgrading a dependency:
`.venv/Scripts/python.exe -m pytest -q tests/test_search_regression.py`. It skips when the file or the index is missing.
