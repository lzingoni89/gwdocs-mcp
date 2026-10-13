---
name: guidewire-docs
description: "Trigger: Guidewire, PolicyCenter, BillingCenter, ClaimCenter, InsuranceSuite, Integration Gateway, IG app, App Events, Gosu, Camel route on Guidewire Cloud, gwdocs. Ground Guidewire development in the official licensed documentation via the gwdocs MCP server before writing or reviewing code."
license: Apache-2.0
metadata:
  author: lzingoni
  version: "1.0"
---

## Activation Contract

Use whenever a task designs, writes, reviews, debugs or explains anything built on Guidewire products
(PolicyCenter, BillingCenter, ClaimCenter, Integration Gateway, App Events, Cloud APIs, Gosu, configuration).
The `gwdocs` MCP server holds the official Guidewire documentation the user exported as PDF. Prefer it over
memory: Guidewire APIs, properties and conventions change between releases.

## Tools (MCP server `gwdocs`)

| Tool | Use |
|------|-----|
| `list_documents` | First call in a session: which documents, releases (`2024.11`, ...) and products are available. |
| `search_docs` | Hybrid search. Query in English with exact identifiers (`allowOverwrite`, `ig.rest.global.spec_copy`, `RouteBuilder`, entity names) or a natural-language question. Filter with `product`, `release` or `doc_id`. |
| `get_section` | Read the whole section behind a hit (`section_id`). Page through long sections with `offset`/`next_offset`; widen a narrow hit with `parent_section_id`. |
| `get_toc` | Browse a document's structure when the right search terms are unknown. |
| `get_page` | Read one PDF page, for exact citation or when a hit spans pages. |
| `get_image` | View an architecture diagram or screenshot referenced as `![...](images/pN_M.png)`. |

## Workflow

1. **Know the target release.** Ask or infer it from the project (build files, `gradle.properties`, product version). Pass `release` to `search_docs` when the library holds more than one; superseded versions are hidden unless `include_superseded` is true.
2. **Search before writing.** Run 1–3 focused `search_docs` queries (identifier query + intent query). Snippets are truncated: never act on a snippet alone.
3. **Read the section.** Call `get_section` on the best hits (set `include_subsections` for overview chapters). Read code samples and property tables in full; they carry the exact names, defaults and constraints.
4. **Look at diagrams when architecture matters** (`get_image`).
5. **Build on what the docs say.** Follow documented patterns, property names, naming conventions and guidelines (e.g. IG development, Camel component and testing guidelines).
6. **Cite.** When an answer or code decision relies on the docs, cite `document_name`, `release` and page(s).

## Hard Rules

- Never invent Guidewire classes, properties, endpoints or configuration keys. If the docs do not cover it, say so explicitly and label anything else as an assumption to verify.
- When docs and existing project code disagree, surface the conflict instead of silently choosing one.
- The documentation is licensed and confidential: do not paste large verbatim excerpts into public places (issues, PRs on public repos, external services). Quote only what the task needs.
- If the server reports a missing index or no documents, tell the user to ingest PDFs (see Maintenance) instead of guessing.

## Maintenance (user-run, project `C:\gw\gwdocs-mcp`)

```bash
cd /c/gw/gwdocs-mcp
.venv/Scripts/gwdocs.exe ingest "<file-or-folder>" --product PolicyCenter   # add or update documents
.venv/Scripts/gwdocs.exe list                                            # what is indexed (current/superseded)
.venv/Scripts/gwdocs.exe search "query" --release 2024.11                # quick check from the shell
.venv/Scripts/gwdocs.exe check <doc_id>/<version_id>                     # extraction quality report
.venv/Scripts/gwdocs.exe stale && .venv/Scripts/gwdocs.exe reingest-stale --yes  # after pipeline upgrades
```

A newer release or revision of the same document becomes `current` automatically; older ones stay queryable.
