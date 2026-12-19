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
re-run the tests and the search evaluation, and commit the lockfile. Lint with `.venv/Scripts/ruff.exe check` and format with `.venv/Scripts/ruff.exe format`;
the CI workflow (`.github/workflows/ci.yml`) runs both checks and the fast test suite (`pytest -m "not slow"`) on every push to `main` and on pull requests.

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

Reading a section differs on purpose between the two interfaces: `gwdocs section <section_id>` prints the
section with its nested subsections (`--no-subsections` leaves them out), while the MCP tool `get_section`
returns the section alone unless `include_subsections` is true, to keep an agent's context small (it lists
the child sections and paginates long ones).

After upgrading gwdocs, run `gwdocs reindex` if search (or the MCP server) reports an older index format:
it rebuilds the index from the library in place, reusing cached embeddings; no PDF is converted again.

## Updating from the documentation site

`gwdocs site` keeps the documents already in the library up to date from https://docs.guidewire.com and imports the
site documents of the followed products that the library does not hold yet: it downloads the PDF the site serves for
each document (`<document url>/pdf/<name>.pdf`) and ingests it like `gwdocs ingest`.
It needs the optional `site` extra (Playwright), which drives the Edge or Chrome already installed to log in; no
browser is downloaded, and the rest of gwdocs and the MCP server do not need it:

```bash
py -m uv sync --extra dev --extra site
```

The login uses the account in two environment variables, `GWDOCS_SITE_USER` and `GWDOCS_SITE_PASSWORD`. They are read
when a command logs in and are never written to the library, the repository or a log; the browser runs headless
with a temporary profile, so no cookie outlives the command. Only the Customer Community login (user and password,
no second factor) is implemented, and the credentials are typed only into a login page on
`https://community.guidewire.com`; any other page is an error. The lines the commands print hide the credentials, also
when a URL holds them wholly or partly escaped (`%2B` for `+`). Known limits: the user name is not hidden when the
site itself sends it inside an `ETag` or in a document URL with its letters re-cased and escaped, nor when
`site-links.json` or a PDF file name already contains it; the password is not involved in any of these.

```bash
.venv/Scripts/gwdocs.exe site link                  # propose the site document of each library document
.venv/Scripts/gwdocs.exe site confirm               # accept every proposed link (or name DOC_IDs)
.venv/Scripts/gwdocs.exe site confirm <doc_id> --url https://docs.guidewire.com/<document url>
.venv/Scripts/gwdocs.exe site update --dry-run      # report what changed, download nothing
.venv/Scripts/gwdocs.exe site update                # download and ingest what changed
.venv/Scripts/gwdocs.exe site discover --product PolicyCenter --product ClaimCenter   # list what the library lacks
.venv/Scripts/gwdocs.exe site discover --import --limit 5                          # import the first five PDFs
```

`site link` logs in once and, for each library document whose link is not confirmed yet, looks for an English site
document with the same title words ("Guide", "Guidewire" and "InsuranceSuite" do not count) that serves a PDF named
like the one the library was built from; several candidates are narrowed by the release (`2026.07.0` is `2026.07` on
the site) and then by the publication date equal to the library revision. When the library release is known, is one
of the site document's versions and its publication date equals the library revision, the proposal records the PDF's
`ETag`, since the library already holds that PDF; otherwise (no release, or `Latest`) it records none, and the first
`site update` downloads the PDF and lets its SHA-256 decide whether it is new. It stores the result in
`library/site-links.json` and prints one row per document: `proposed`, `ambiguous` (with its candidates below it),
`unmatched` or `confirmed`. A proposal whose site URL carries the credentials is stored as `unmatched`, with a note.
The site commands write `site-links.json` one at a time, under `site-links.json.lock`, and a command whose link
entries were read before another command changed the file stops with `changed while this command ran` instead of
writing over that change; run it again.
Review the file once: `site confirm` accepts the proposed links of the documents in the library (or of the named
DOC_IDs), and `site confirm <doc_id> --url <url>` picks the site document of an ambiguous or unmatched one (the
address `https://docs.guidewire.com` is removed only when `/`, `?` or `#` or nothing follows it). The file can also be
edited by hand; a `confirmed` entry needs `url` (the document URL as the site lists it, e.g.
`cloud/is/202607/configpc`: a relative path without a scheme, a leading `/`, a `..` segment or a backslash) and `pdf`
(a single file name ending in `.pdf`, without a folder, a drive or a Windows device name such as `NUL` or `CONIN$`),
and `etags` maps URLs to ETag strings. `site confirm` refuses a proposal that breaks these rules and confirms nothing,
and `site update` refuses a file whose links of documents in the library break them before logging in.

`site update` logs in once and checks, for every confirmed link, the PDF of the linked document and of the newest
release of that document on the site. A PDF whose `ETag` differs from the one stored in `etags` for that URL is
downloaded into a temporary folder outside the library and ingested (the linked release first, so the newest is the
current version); a PDF already in the library is still skipped by its SHA-256. The `ETag` is stored only when the
ingest succeeded, and only if the link still names the same `url` and `pdf` after the ingest, so a link confirmed or
changed while the command ran is kept. A confirmed link of a document no longer in the library is skipped with a
note, before the links are checked. Redirects are not followed: a redirecting answer (301, 302, 303, 307 or 308) is an
error, except the redirect back to the document, which is how the site answers for a PDF it does not have. A PDF the
site does not serve or fails to send, or a version selector that fails, is reported, and the PDFs already downloaded
(of that document too), the linked PDF of a document whose version selector failed and the other documents still
update; the command then exits 1. A new release is a full conversion (about 3 s per page), so one run can take hours: run `--dry-run` first, and
schedule the command with the Windows Task Scheduler if wanted.

`site discover` finds the site documents the library does not hold yet, for new products, new sections and new
releases. It logs in once and lists the English documents of the followed products (compared ignoring case, spaces
and punctuation, so `--product "Policy Center"` follows PolicyCenter) that belong to the followed release or to no
release, and whose URL no entry of `site-links.json` names, neither as its `url` nor as a key of its `etags` (so the
newer release `site update` already imports is not listed again). Paths under `self-managed/`, `portal/` and `l10n/`
(old self-managed versions, the legacy portal and translations) and documents in another language are left out. The
followed release is the newest one of the site (its releases are named in alphabetical order, so a new release is
picked up without changing anything) unless `--release NAME` names one. `--product` (repeatable) and `--release` are
remembered in `site-links.json` under `discover` and used when the command is run without them; given again, they
replace the remembered ones (`--release ""` goes back to the newest release). Without products, given or remembered,
the command fails before logging in; names that are blank or only punctuation count as no products. The catalogue rows
of one URL are one document (the first row's id and title, the products of all of them), listed, downloaded and
counted once. Each line gives the document URL, its versions, its title and the PDF it serves
(named after the DITA map of its build record), or `no PDF` with the build type (`yarn` for a Docusaurus site) or
`no build record`; `--json` prints the list as JSON (with `--import`, what the import reports then goes to stderr). Without `--import` nothing is downloaded and only the options are
written.

`site discover --import` downloads each listed PDF (the first `--limit N` of them, default all) into a temporary
folder outside the library and, before ingesting it, reads from its cover the `doc_id` the ingest will give it. A
document the library does not hold yet (no version of that `doc_id` and no entry in `products.json`) is ingested
with the products the catalogue names for it, as `gwdocs ingest --product ...` does; any other is ingested like
`gwdocs ingest` without `--product`, so its tags stay as `products.json` and its versions have them, and nothing
about them is written afterwards. A PDF whose cover cannot be read is an error for that document. Right after each
ingest it records a `confirmed` link in `site-links.json` with the document URL, the PDF name and the PDF's `ETag`
(an empty one when the site sent none, which never matches, so `site update` still downloads it), so an interrupted
run keeps what it finished and `site update` keeps the document current. A PDF that produces a document already
linked (a document shared by several products, or another release of a linked one) only adds its URL and `ETag`
(empty when the site sent none) to that link's `etags`, whose `url` stays as it was, so the URL is not listed again;
a link whose `etags` is not an object of strings is reported as an error for that document and left as it is. A PDF
the library already holds is not converted again and is still linked. Documents without a PDF are only listed: importing them from HTML is not
implemented. A build record whose PDF name is not a single `.pdf` file name, a catalogue URL that is not a relative site
path, or a document whose URL, PDF name, `ETag` or catalogue product names carry the credentials is reported as an error for that document
and skipped; redirects are not followed. One failing document does not stop the others; the command then exits 1.

The downloaded PDFs and the library hold licensed Guidewire content: automated download depends on the terms of your
account, and neither the library nor the downloads belong in a public repository.

## Cloud Assurance rules

Each release of the Guidewire Cloud Assurances IntelliJ plugin is imported as a versioned, data-only ruleset:

```bash
.venv/Scripts/gwdocs.exe rules import "CloudAssurancesPlugin-Java-<version>.zip"
.venv/Scripts/gwdocs.exe rules list            # --json for details
.venv/Scripts/gwdocs.exe rules check src/main/java/Foo.java --product IntegrationGateway   # --language java|gosu, --no-style, --json
```

The import reads the plugin's resource files (`plugin.xml`, inspection descriptions, message bundle,
`nameValue.properties`, inspection profiles) and the string constants of a few class files (no bytecode is
decompiled), and writes `library/rules/<language>/<version>/ruleset.json` plus a copy of the zip as
`source.zip`: the rules (level, title, `message` and `messages` variants, patterns such as `classes`,
`method_regex` and `guard_regexes`), the other rule names of the bundle as reference rules, the internal
API map (`internal_api`: replacement and level per class or member) and the plugin's other lists as
`settings` (allowed Camel logger and router, disallowed REST handler imports, mock packages and classes).
Anything it could not find or recognise is listed as a warning.

The InsuranceSuite Cloud Assurances plugin (`CloudAssurancesPlugin-<studio version>-<version>.zip`, whose jar is
`lib/cloud-assurances-plugin-<studio version>-<version>.jar`) is imported the same way as a ruleset of its own,
`insurancesuite`, beside the Java one and without replacing it:

```bash
.venv/Scripts/gwdocs.exe rules import "CloudAssurancesPlugin-<studio version>-<version>.zip"
```

It is stored as `library/rules/insurancesuite/<version>/` (the plugin version) with the Studio version of the jar name
as `studio_version`. Every inspection of the plugin (Gosu, XML, JSON, YAML and Java ones, and those without a
language) is a rule with its `language` as written in `plugin.xml` (null when absent) and the same id, title, level,
description, messages and standard the Java import derives; an id that the plugin repeats for several languages is
kept once per language. The internal API map and settings of its `nameValue.properties` are read as for the Java
plugin. It is a catalog: `rules check` and the MCP tool `check_code` do not use it, so their findings are the same with
or without it. `rules list` shows it as one more row (`insurancesuite`).

When Guidewire ships a new plugin release, import it the same way: the last imported ruleset of each
language is the current one, and re-importing a version replaces it. Rulesets are licensed content, so they
live in the gitignored library and the repository holds no rule data.

`rules check` reads the language from the extension (`.java`; `.gs`, `.gsx`, `.gst` for Gosu) or `--language`,
and checks both languages against the current Java plugin ruleset (the plugin release is the ruleset; the
source language only changes how imports are read); Gosu files are also checked against the Studio inspections
(see below). It prints one line per finding
(`<file>:<line>  <LEVEL>  <rule_id>  <message>`, plus `-> <replacement>` when known) and exits 1 when there
are findings. With `--product`, rules for other products are skipped (the logger rule applies to
`IntegrationGateway` only); the file-system rule skips paths under `/src/test/`.

The check is textual: comments are removed, then imports, fully qualified names and the simple names of
imported classes are matched against the rules (JDBC, file system, keystore, multithreading, logger,
cryptography, internal APIs). It is not the type analysis the IntelliJ plugin performs: it does not replace
the plugin, but keeps generated code from starting out in violation. Reference rules are listed, not checked.

### Guidewire Studio inspections

`rules import` also takes the directory of an InsuranceSuite application (or its `studio/` or `studio/plugins/`
directory) and imports the inspections of its Guidewire Studio IntelliJ plugins as the `studio` ruleset:

```bash
.venv/Scripts/gwdocs.exe rules import C:/gw/<app>        # or C:/gw/<app>/studio, C:/gw/<app>/studio/plugins
```

It reads the jars under `plugins/ij-studio-extras/lib` (Guidewire Inspections, required), `plugins/ij-studio/lib`
(Guidewire Studio), `plugins/ij-gosu/lib` (OS Gosu) and `plugins/gradle-plugins/ij-studio-gradle-plugins.jar` (code
style); a missing optional plugin is a warning. As with the Cloud Assurances plugin, only resource files
(`plugin.xml`, message bundles, inspection descriptions, templates, `Project.xml`) and the string constants of
class files are read. It writes `library/rules/studio/<version>/ruleset.json` (the version of the Guidewire
Inspections plugin) without copying the jars; `sources` lists each jar read with its sha256. The metadata schemas
(every `*.xsd` directly in `com/guidewire/studio/metadata/` of the Guidewire Studio jars, such as `datamodel.xsd` and
`typelists.xsd`) are copied to `library/rules/studio/<version>/schemas/`. The ruleset holds:

- `rules`: one per inspection of the three plugins, in plugin order, with id (`XT-026`, `GS-002`, ... or the short
  name when there is none), title, plugin, group, language, level, `enabled_by_default`, description, `message`
  and `messages`. A few inspections also name the text check that covers them (`check`) and the class and
  method names read from their class files (`patterns`).
- `conventions`: the Gosu and Java code style of `Project.xml` (`options`, `indent`, `import_layout`), the Gosu
  live templates (`name`, `description`, `text`, `variables`), the file templates and the formatter samples.
- `gosu_errors`: the Gosu compiler message catalog (`{key: message}`) of the default-locale
  `GosuErrorMessages.properties` found in the OS Gosu jars; the translated variants are not read. A missing file is
  a warning and an empty map.
- `schemas`: the metadata schemas copied to `schemas/` (`{file name: sha256}`). None found is a warning and an empty
  map (a missing Guidewire Studio plugin is only its `plugin ij-studio not found` warning).

`rules list` shows the `studio` ruleset beside the Cloud Assurance one.

Given the application directory (the one holding `modules/` and `studio/`), the import also stores the PCF schema of
that application, `modules/pcf.xsd`, the schema the PCF files of `modules/configuration/config/web/pcf/` name. It is per
application (ContactManager, BillingCenter, ClaimCenter and PolicyCenter each ship their own), so it is kept per product
and not in the shared `studio` ruleset: `library/rules/pcf/<Product>/pcf.xsd` plus `schema.json` (`{schema, product,
product_code, app_version, sha256, imported_at}`), where `Product` and `product_code` are `product.name` and
`product.code` of `modules/configuration/product.properties` and `app_version` is `project-version` of
`project-version.properties` (null when absent). The import prints one more line,
`pcf/<Product>  imported|reimported  schema=pcf.xsd`; importing the same application again replaces its schema and
keeps `imported_at` while the file is unchanged. Import each application directory once to have its PCF schema (the
`studio` ruleset is the same for all of them and is simply re-imported). The `studio/` and `studio/plugins/` directories, and an application without
`modules/pcf.xsd`, import as before, without a warning. A `pcf.xsd` whose `product.name` is missing or not made only of
letters, digits, `_`, `-` and `.` (it becomes a directory name) is a warning and is not stored. `rules list` prints the
PCF schemas after the rulesets under `PCF schemas:` (product, code, app version, import time); `rules list --json`
lists only the rulesets.

`rules validate` (and the MCP tool `validate_metadata`) checks entity and typelist metadata XML against those schemas,
and PCF files against the PCF schema of their product:

```bash
.venv/Scripts/gwdocs.exe rules validate config/extensions/entity/Contact.etx   # --kind entity|typelist|pcf, --json
.venv/Scripts/gwdocs.exe rules validate config/web/pcf/claim/ClaimSummary.pcf --product ClaimCenter
```

The schema follows the extension, or `--kind`: `entity` (`.eti`, `.etx`, `.eto`) uses `datamodel.xsd`, `typelist`
(`.tti`, `.ttx`, `.tix`) uses `typelists.xsd`. A valid file prints `<file>: valid (schema <name>, studio <version>)`
and exits 0; otherwise each error prints as `<file>:<line>:<column>: <message>` in document order and the command
exits 1 (malformed XML is the single error of the parser). `--json` prints `{version, schema, valid, errors}`. An
unknown extension without `--kind`, a missing file, no `studio` ruleset, a `studio` ruleset without schemas (imported
before they were copied: import the application directory again) or a schema missing on disk is an `error: ...` with
exit 1. A schema only loads the content the import recorded: a file of the schema directory is loaded only when the
sha256 of its bytes is one the import recorded (`schemas` of the Studio ruleset, or `sha256` of the PCF `schema.json`),
whatever its name, case or link. A schema whose own content was not recorded is `error: metadata schema <name> in
<directory> is not the one the import recorded; import the application directory again ...`, so a schema edited by
hand in the library is refused until the application is imported again; one that includes or imports a file outside
its directory, or a file whose content was not recorded, is an `error: cannot compile the metadata schema ...`. The document is parsed without resolving entities (an entity reference is reported, never expanded; a document that
declares entities is rejected), loading DTDs or touching the network. The check is structural: it does not know whether the entities, typelists or columns a
file references exist, which Guidewire Studio and the build still verify. The schemas are the ones Studio ships for
editing: some base platform files use attributes they do not declare, so an error on a base `.eti` or on a
typecode without `desc` may be the schema being stricter than the platform, not a defect in the file.

A `.pcf` file (or `--kind pcf`) is validated against `library/rules/pcf/<Product>/pcf.xsd`: the product is `--product`
(any case), or the only product imported when it is omitted; an unknown product, or several imported without
`--product`, is an error listing the imported products, and no PCF schema at all is an error asking to import an
application directory. A valid file prints `<file>: valid (schema pcf.xsd, <Product> <app_version>)`, errors print as
for metadata, and `--json` prints `{product, schema, valid, errors}`. The Studio ruleset is not needed for it, and
`--product` is ignored for entity and typelist files. The parsing is the same hardened one and the check is as
structural: widget ids, referenced PCF files, entities and Gosu expressions inside attributes are not checked, which
Guidewire Studio and the build still do. Validate a PCF file against the schema of the application it belongs to: the
schemas differ between products.

`rules check` (and the MCP tool `check_code`) also checks Gosu files (`.gs`, `.gsx`, `.gst`, or `--language gosu`)
against thirteen Studio inspections when a `studio` ruleset is imported, in addition to the Cloud Assurance rules;
either ruleset is enough for Gosu, while Java files are checked only against the Cloud Assurance ruleset and never
run the Studio checks. Comments and string literals are ignored, and each of the first ten checks uses the class and
method names of the inspection's `patterns` (a rule whose needed names are missing is not checked):

| Id | Check | Reported |
|----|-------|----------|
| XT-026 | `new_date` | `new Date()` / `new java.util.Date()` without arguments |
| XT-027 | `where_then_filter` | `.where(...)` (not `.whereTypeIs(...)`) directly followed by another filtering call of the inspection's list (`.where(`, `.firstWhere(`, `.first()`, `.HasElements`, ...) |
| XT-028 | `where_count` | `.where(...)` followed by `.Count`, `.count()`, `.size()` or `.length` compared with `0` or `1` |
| XT-029 | `select_then_filter` | `.select(...)` directly followed by `.where(`, `.firstWhere(`, `.singleWhere(` or `.whereTypeIs(` |
| XT-030 | `query_intersect` | `.intersect(` in a file that references the package of the inspection's query class |
| XT-032 | `new_entity_bundle` | `new` of the inspection's bundle class (simple or qualified name) |
| XT-033 | `explicit_commit` | `.commit()` inside the block passed to `runWithNewBundle(` |
| XT-037 | `big_number` | `new BigDecimal(` / `new BigInteger(` with a numeric or string literal |
| XT-038 | `big_number_value_of` | `BigDecimal.valueOf(` / `BigInteger.valueOf(` with a numeric literal |
| XT-046 | `driver_manager` | `DriverManager.getConnection(` |
| XT-009 | `redundant_semicolon` | a `;` that ends a line (a trailing comment may follow), except on the last `uses` line and after an `if` without braces |
| XT-005 | `line_length` | a line longer than 120 characters, comments included and trailing whitespace excluded; the match is `<length>/120` |
| XT-019 | `private_var_name` | a field declared without `public`, `protected` or `internal` (Gosu fields are private by default; constants and anonymous class fields included) whose name does not start with `_` |

The last three are optional style conventions that the plugin ships disabled and that need no `patterns`; they are
checked by default whenever the ruleset names them. On existing code they can add thousands of findings: `rules check
--no-style` (MCP `check_code` with `style: false`; default `true`) leaves out these three and only them, while the
other Studio checks and the Cloud Assurance checks run as before. `list_assurance_rules` marks them with
`style: true`. The 120-character limit is fixed (the plugin reads its right margin
from the IDE settings). When an inspection has no message of its own, the finding's message is its title. A
library imported before these checks existed lists the three inspections as not checked: after upgrading, import
the application directory again (`gwdocs rules import C:/gw/<app>`). Measured against a Guidewire Studio run over
the Gosu sources of one application, they report the same lines, except that `line_length` reports the long line
itself where the plugin reports the line where the enclosing statement or declaration (with its doc comment) starts.

A Studio finding has the same shape and output line as a Cloud Assurance one (inspection id, level and message;
`#ref` and `{0}` in the message become the matched member name); all findings of a file are ordered by line, then
rule id. With `--json` the result adds `studio_version` when the Studio checks ran. The exit code is unchanged:
findings of any level, including `INFO`, exit 1. The rest of the catalog is listed (MCP `list_assurance_rules`
with `language="gosu"`) but not checked.

These are text patterns without type information, not the inspections Guidewire Studio runs: false positives (for
example a `.where(...)` on a type that is not a collection) and misses (calls through variables, chains split by
other expressions) are possible. They keep generated Gosu from starting out with the most common findings; the
Studio inspections in IntelliJ remain the reference.

## Agent integration

MCP server entry (Pi: `~/.gentle-shell/agent/mcp.json` or `~/.pi/agent/mcp.json`):

```json
"gwdocs": {
  "command": "C:/gw/gwdocs-mcp/.venv/Scripts/gwdocs-mcp.exe",
  "env": { "GWDOCS_HOME": "C:/gw/gwdocs-mcp/library", "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1" },
  "lifecycle": "lazy", "exposure": "direct", "timeout": 120
}
```

Tools: `search_docs`, `get_section`, `get_page`, `get_toc`, `list_documents`, `get_image`, and for the Cloud
Assurance rules and Studio inspections `list_assurance_rules`, `check_code`, `lookup_internal_api`,
`get_gosu_conventions`, `lookup_gosu_error` and `validate_metadata` (they read the rulesets of `GWDOCS_HOME` and work without a
documentation index). `list_assurance_rules` with `language="gosu"` adds a `studio` section (version and each
inspection with whether it is `checked`, plus `style: true` on the three style inspections). When an `insurancesuite`
ruleset is imported, it also adds an `insurancesuite` section (`version`, `studio_version`, `rules`) with the rules of
that plugin whose language matches the requested one (`gosu` the Gosu rules, `java` the Java ones; rules without a
language are always included), each with id, title, language, standard, level, description and `checked: false`;
`language="xml"`, `"json"` or `"yaml"` returns only that section (an error asks for the import when there is none); `check_code(code,
language, product, path, style=true)` runs those style checks unless `style` is `false` (for existing code where only
defects matter); `get_gosu_conventions` returns the `version` and `conventions` of the
current Studio ruleset. `lookup_gosu_error(text, limit=10)` interprets a Gosu compile error: `text` is a message key
or the message as Studio or the build prints it (a `Foo.gs:12: error: ` prefix may stay), and the result
`{version, text, matches: [{key, message}], truncated}` lists the exact key, then the catalog templates the message
matches with each `{n}` standing for any text (longest first; a template of 12 characters or more may also appear
inside the text), and only when none of those match, the templates sharing the most words (at least two) with it. A
Studio ruleset imported before the catalog existed asks for `gwdocs rules import <application directory>` again.
`validate_metadata(content, kind, product=None)` validates generated metadata XML (`kind` is `entity`, `typelist` or
`pcf`, required) and returns `{version, schema, valid, errors: [{line, column, message}]}` (`{product, schema, valid,
errors}` for `pcf`), like `rules validate`; it checks the structure against the schema, not references to other
entities or typelists, nor PCF widget ids, referenced PCF files, entities or Gosu inside attributes. A Studio ruleset
without schemas asks for the import again; for `pcf`, `product` picks the PCF schema (default: the only product
imported) and is ignored for the other kinds, and a library without PCF schemas asks to import the application
directory.
Copy `skills/guidewire-docs/` into the agent's skills directory so the agent consults the docs on any
Guidewire task: it calls `list_assurance_rules` before generating Guidewire Java or Gosu code (and
`get_gosu_conventions` once before writing Gosu), then runs `check_code` and fixes the findings (with
`lookup_internal_api` for replacements) before presenting it; generated entity and typelist metadata and PCF files go
through `validate_metadata` first. `HF_HUB_OFFLINE=1` keeps the cached embedding model from calling Hugging Face.

## Tests

```bash
GWDOCS_SAMPLE_PDF="<path to a Guidewire PDF>" .venv/Scripts/python.exe -m pytest -q -m "not slow"
```

Tests needing the licensed sample PDF skip when `GWDOCS_SAMPLE_PDF` is unset.

`tests/test_search_regression.py` (marker `slow`) checks the ranking against the real library: every query in
`library/eval_queries.json` (`[{"query", "expect", "max_rank"?}]`, gitignored) must find its expected section or
text at rank 1. Run it after changing ranking code or upgrading a dependency:
`.venv/Scripts/python.exe -m pytest -q tests/test_search_regression.py`. It skips when the file or the index is missing.
