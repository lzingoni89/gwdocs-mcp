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
| `list_documents` | First call in a session: which documents, products and versions are available. |
| `search_docs` | Hybrid search. Query in English with exact identifiers (`allowOverwrite`, `ig.rest.global.spec_copy`, `RouteBuilder`, entity names) or a natural-language question. Narrow with `product` or `doc_id`; avoid `release` (see Workflow step 1). |
| `get_section` | Read the whole section behind a hit (`section_id`). Page through long sections with `offset`/`next_offset`; widen a narrow hit with `parent_section_id`. |
| `get_toc` | Browse a document's structure when the right search terms are unknown. |
| `get_page` | Read one PDF page, for exact citation or when a hit spans pages. |
| `get_image` | View an architecture diagram or screenshot referenced as `![...](images/pN_M.png)`. |
| `list_assurance_rules` | Guidewire Cloud Assurance rules of the current plugin release: id, title, standard, level, products, whether `check_code` checks it. With `language: "gosu"` it adds a `studio` section listing the Guidewire Studio inspections (`checked` marks the ones `check_code` covers). When the InsuranceSuite Cloud Assurances plugin is imported, an `insurancesuite` section (`version`, `studio_version`, `rules`) lists its rules of the requested language plus those without one, all `checked: false`; `language: "xml"`, `"json"` or `"yaml"` returns only that section, for XML, JSON or YAML configuration files. Call before writing Guidewire Java or Gosu code. |
| `check_code` | Check generated Java or Gosu (`language`, optional `product` such as `IntegrationGateway`, optional `path`) against the rules; returns findings with line, level, message and replacement. On Gosu it also reports Studio inspection findings (ids such as `XT-026`) and `studio_version`; `style: false` leaves out the three Studio style checks (default `true`). |
| `lookup_internal_api` | Replacement, level or removal for a Guidewire internal class or member (`com.guidewire.x.Util`, `...Util.method()`). |
| `get_gosu_conventions` | Gosu conventions of the imported Guidewire Studio plugins: code style (options, indent, import layout), live templates, file templates, formatter samples. Call once before writing Gosu. |
| `validate_metadata` | Validate generated entity (`kind: "entity"`: `.eti`, `.etx`, `.eto`) or typelist (`kind: "typelist"`: `.tti`, `.ttx`, `.tix`) metadata XML against the Guidewire Studio schema (`datamodel.xsd`, `typelists.xsd`), or a PCF file (`kind: "pcf"`: `.pcf`) against the `pcf.xsd` of its application (`product` such as `ClaimCenter`; optional when only one application was imported); returns `valid` and `errors` with line, column and message. Structure only: it does not check that referenced entities, typelists or columns exist, nor PCF widget ids, referenced PCF files, entities or Gosu inside attributes. |
| `lookup_gosu_error` | Interpret a Gosu compile error from Studio or the build: pass the printed message (the `File.gs:12: error:` prefix may stay) or its key; returns the matching entries `{key, message}` of the Gosu compiler message catalog, where `{n}` marks the arguments. |

## Workflow

1. **Narrow by product, not by release.** Searches already use the current (last imported) version of each document. Most documents report `Latest`, another release string, or none, so passing `release` silently hides most of the library: leave it out. Filter with `product` (`PolicyCenter`, `BillingCenter`, `ClaimCenter`, `IntegrationGateway`, `AppEvents`, ...) or `doc_id`. Use `release` only with `doc_id` and `include_superseded: true` to compare versions of one document. Still note the project's target version (build files, `gradle.properties`) and flag when the docs' release differs from it.
2. **Search before writing.** Run 1–3 focused `search_docs` queries (identifier query + intent query). Snippets are truncated: never act on a snippet alone.
3. **Read the section.** Call `get_section` on the best hits (set `include_subsections` for overview chapters). Read code samples and property tables in full; they carry the exact names, defaults and constraints.
4. **Look at diagrams when architecture matters** (`get_image`).
5. **Build on what the docs say.** Follow documented patterns, property names, naming conventions and guidelines (e.g. IG development, Camel component and testing guidelines).
6. **Cite.** When an answer or code decision relies on the docs, cite `document_name`, `release` and page(s).
7. **Respect Cloud Assurance rules.** Before generating Guidewire Java or Gosu code (xCenters or Integration Gateway), call `list_assurance_rules`. After generating it, run `check_code` with the right `language` and `product`, fix every finding (use `lookup_internal_api` for internal-API replacements) and re-run it before presenting the code. `check_code` is a text check of imports and qualified names, not the type analysis the IntelliJ plugin performs: it does not replace the plugin, but keeps generated code from starting out in violation. Reference rules are listed but not checked: follow them by reading their titles. The same holds for the `insurancesuite` rules (`CPD-...`, `JPD-...`): `check_code` never reports them, so follow their titles and descriptions yourself, including for XML, JSON and YAML files (`list_assurance_rules` with that `language`).
8. **Follow the Gosu conventions.** Before writing Gosu, call `get_gosu_conventions` once and follow it: indentation and options of the Gosu code style, import layout, and the shape of the live and file templates (e.g. enhancements, classes). `check_code` on Gosu also reports Guidewire Studio inspections (`XT-...` ids such as `new Date()`, `where(...)` followed by another filter, `where(...).Count == 0`, `new BigDecimal(1)`, `.commit()` inside `runWithNewBundle`): fix them like the Cloud Assurance findings. They are text patterns without type information, so a finding can be a false positive; say so instead of contorting the code, and do not assume code without findings passes the Studio inspections.
   It also reports three optional style conventions (`XT-009` a `;` ending a line, `XT-005` a line over 120 characters, `XT-019` a private field, including a field without modifier or a constant, whose name lacks the leading `_`): follow them in new Gosu, but do not restyle existing code the user did not ask to change. They are on by default; when checking existing code where only defects matter, call `check_code` with `style: false` to leave out these three (`list_assurance_rules` marks them with `style: true`), and keep `style` on for code you generate.
9. **Validate generated metadata.** Before presenting entity or typelist metadata (`.eti`, `.etx`, `.tti`, `.ttx`), run `validate_metadata` with the whole document and `kind` (`entity` or `typelist`), fix every error and re-run it. It checks the structure against the Studio schema only: confirm that the entities, typelists and columns it references exist (search the docs or the project's metadata) instead of assuming it. Do the same for PCF files (`.pcf`) with `kind: "pcf"` and the `product` of the application they belong to (each application has its own PCF schema); widget ids, referenced PCF files and the Gosu inside attributes are not checked.

## Hard Rules

- Never invent Guidewire classes, properties, endpoints or configuration keys. If the docs do not cover it, say so explicitly and label anything else as an assumption to verify.
- When docs and existing project code disagree, surface the conflict instead of silently choosing one.
- The documentation is licensed and confidential: do not paste large verbatim excerpts into public places (issues, PRs on public repos, external services). Quote only what the task needs.
- If the server reports a missing index or no documents, tell the user to ingest PDFs (see Maintenance) instead of guessing.
- Never present Guidewire Java or Gosu code with open `check_code` findings without saying which ones remain and why. If the rule tools report no imported ruleset, tell the user to run `gwdocs rules import <zip>` (Cloud Assurances plugin, Java-only or InsuranceSuite) or `gwdocs rules import <application directory>` (Guidewire Studio inspections and Gosu conventions).

## Maintenance (user-run, project `C:\gw\gwdocs-mcp`)

```bash
cd /c/gw/gwdocs-mcp
.venv/Scripts/gwdocs.exe ingest "<file-or-folder>" --product PolicyCenter   # add or update documents
.venv/Scripts/gwdocs.exe list                                            # what is indexed (current/superseded)
.venv/Scripts/gwdocs.exe search "query" --product PolicyCenter           # quick check from the shell
.venv/Scripts/gwdocs.exe check <doc_id>/<version_id>                     # extraction quality report
.venv/Scripts/gwdocs.exe stale && .venv/Scripts/gwdocs.exe reingest-stale --yes  # after pipeline upgrades
.venv/Scripts/gwdocs.exe rules import "CloudAssurancesPlugin-Java-<version>.zip"  # each new Cloud Assurances plugin release
.venv/Scripts/gwdocs.exe rules import "CloudAssurancesPlugin-<studio version>-<version>.zip"  # InsuranceSuite plugin (insurancesuite ruleset)
.venv/Scripts/gwdocs.exe rules import C:/gw/<app>                                   # Studio inspections, Gosu conventions and the app's PCF schema
.venv/Scripts/gwdocs.exe rules check <file.java|file.gs> --product IntegrationGateway  # check a file from the shell
.venv/Scripts/gwdocs.exe rules validate <file.eti|file.ttx|file.pcf>                    # validate entity, typelist or PCF (--product)
```

The last imported version of a document becomes `current` automatically; older ones stay queryable. Product tags
live per document in `library/products.json` and carry over to new versions.
