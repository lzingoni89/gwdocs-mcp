# Feature: studio-inspections — Guidewire Studio plugin knowledge in the MCP

Import the inspections, Gosu conventions, compiler messages and metadata schemas that ship with the Guidewire Studio IntelliJ plugins of an InsuranceSuite application, and expose them through the rules tools. Branch `feat/studio-inspections`.
The plugin content is licensed: it lives under the gitignored library, and the repository holds no Guidewire data (tests build synthetic Studio directories).

## Specs
- S1. User request: "abrí ContactManager, y en la parte de plugins se ven 3 relacionados a Guidewire (Guidewire Inspections, Guidewire Studio y OS Gosu), podemos buscar ahi los plugins (C:\gw\santaluc\contactmanager)? me gustaría que los analises y veas la factibilidad de importarlos para mejorar el MCP. Ya que estamos busquemos lo mismo en los otros centers por si hay alguna diferencia."
- S2. Approved proposal, first row: "Catálogo XT + descripciones como reglas de referencia Gosu | Importador nuevo, chico (lee `plugin.xml`, bundle y HTML)"; delivery shape proposed and approved: "`gwdocs rules import` aceptando el directorio `studio/` de un center, como ruleset `gosu-studio/25.3.4`".
- S3. Approved proposal, second row: "Chequeo de texto para unas 8–10 reglas XT de patrón simple | Extensión del checker actual, reimplementando cada patrón | Medio-alto, con falsos positivos posibles por no tener tipos".
- S4. Approved proposal, third row: "Code style, live templates y file templates | Chico | Medio: el código generado sale con el formato de Studio".
- S5. Approved proposal, fourth row: "Catálogo de errores del compilador | Chico | Bajo-medio".
- S6. Approved proposal, fifth row: "`datamodel.xsd` / `typelists.xsd` para validar `.eti`/`.etx`/`.tti` | Tool nueva | Medio, solo si generás metadata con el MCP".
- S7. User, on order and the closing validation: "bueno, avancemos primero con todo esto, empezando por los primeros 3, pero cuando terminemos con todo, me gustaría que valides por tu cuenta cloud assurance en alguno de los centers, y yo ejecuto el plugin desde intellij y comparamos resultados, te parece?"

## Design
### Studio directory layout (25.3.4, identical in the four applications: 85 jars, same sha256)
- `<app>/studio/plugins/ij-studio-extras/lib/*.jar` — "Guidewire Inspections" (`META-INF/plugin.xml` id `com.guidewire.studio-inspections`), 49 `localInspection`, bundle `com/gw/IjExtrasInspectionsBundle.properties`, `inspectionDescriptions/*.html`, class `com/guidewire/IjExtrasInspectionID.class` whose string constants alternate implementation class simple name and id (`XT-001`..`XT-049`).
- `<app>/studio/plugins/ij-studio/lib/` — "Guidewire Studio": `ij-studio-<v>.jar` (plugin.xml, 12 `localInspection`), `studio-resources.jar` (bundle `com/guidewire/studio/messages/Studio.properties`, descriptions, `com/guidewire/studio/metadata/datamodel.xsd`, `typelists.xsd`).
- `<app>/studio/plugins/ij-gosu/lib/` — "OS Gosu": `ij-gosu-<v>.jar` (plugin.xml, 8 `localInspection`, `liveTemplates/Gosu.xml`), `gosu-resources-<v>.jar` (bundles under `gw/gosu/ij/messages/`, descriptions, `fileTemplates/internal/*.ft`, `gw/gosu/ij/psi/formatter/samples/*.txt`).
- `<app>/studio/plugins/gradle-plugins/ij-studio-gradle-plugins.jar` — `idea/codeStyles/Project.xml`.
- A `localInspection` names its texts with `bundle="a.b.Bundle"` + `key` (title, often prefixed by an id such as `XT-026: ` or `GS-001: `) and `groupKey`; `shortName` is optional (default: implementation class simple name without `Inspection`); `language`, `level`, `enabledByDefault`.
- Only resource files and class string constants are read; no bytecode.

### Ruleset
`gwdocs rules import <dir>` accepts the application directory, its `studio/` directory or the `plugins/` directory, and writes `<library>/rules/studio/<version>/ruleset.json` (version of the Guidewire Inspections plugin; no copy of the jars). Same envelope as the Cloud Assurance ruleset with `language: "studio"`, `plugin_id: "guidewire-studio"`, `source_sha256` (digest of the names and digests of the jars read), `sources` (jar name -> sha256), empty `reference_rules`, `internal_api`, `settings`, plus:
- `rules[]`: one per `localInspection` of the three plugins: `{id, short_name, title, plugin, group, language, level, enabled_by_default, description, message, messages, standard: null, applies_to: [], check, patterns}`. `id` is the id prefix of the title, else the `IjExtrasInspectionID` id of the implementation class, else the short name; `title` has the prefix removed. `messages` are the bundle keys that extend the title key (`<key>.error` -> `error`); `message` is `messages.error` when present.
- `check` names the text check of S3 (null for the rest); `patterns` holds the class and method names read from the string constants of the implementation class and its inner classes (`classes`: qualified names, `methods`: identifiers).
- `check` by implementation class simple name (without `Inspection`): `UseOfNewDate` -> `new_date`, `WhereWithLimitingFunction` -> `where_then_filter`, `CollectionWhereCountEqualsOneOrZero` -> `where_count`, `SelectWithLimitingFunctions` -> `select_then_filter`, `QueryWithIntersect` -> `query_intersect`, `NewEntityBundleImpl` -> `new_entity_bundle`, `ExplicitCommit` -> `explicit_commit`, `BigDecimalInstantiation` -> `big_number`, `BigDecimalValueOf` -> `big_number_value_of`, `GosuDriverManagerGetConnection` -> `driver_manager`. `patterns` is filled only for rules with a check: constants of `<Impl>.class` and `<Impl>$*.class` in order, `classes` = dotted qualified names ending in a capitalized segment, `methods` = single identifiers; bundle keys and any text with spaces are dropped; empty keys are omitted.
- `conventions` (S4): `code_style` (the Gosu and Java sections of `Project.xml`: scalar options, indent options, import layout), `live_templates[]` (`name`, `description`, `text`, `variables`), `file_templates{name: text}`, `formatter_samples{name: text}`.
- A missing optional piece is a warning, not an error; a directory without the Guidewire Inspections plugin is an error before anything is written.

### Text checks for Gosu (S3)
Run by `check_code` / `rules check` for Gosu sources when a Studio ruleset is imported, in addition to the Cloud Assurance checks; comments and string literals are ignored. Each uses the names in the rule's `patterns` and reports the rule's id, level and message.
- `new_date` (XT-026): `new Date()` / `new java.util.Date()` without arguments.
- `where_then_filter` (XT-027): `.where(...)` directly followed by another filtering call of the rule's list (`.where(`, `.firstWhere(`, `.first()`, `.HasElements`, ...).
- `where_count` (XT-028): `.where(...)` followed by `.Count`, `.count()`, `.size()` or `.length` compared with `0` or `1`.
- `select_then_filter` (XT-029): `.select(...)` directly followed by `.where(`, `.firstWhere(`, `.singleWhere(` or `.whereTypeIs(`.
- `query_intersect` (XT-030): `.intersect(` in a file that references `gw.api.database`.
- `new_entity_bundle` (XT-032): `new EntityBundleImpl(` (simple or qualified).
- `explicit_commit` (XT-033): `.commit()` inside the block passed to `runWithNewBundle(`.
- `big_number` (XT-037): `new BigDecimal(` / `new BigInteger(` with a numeric or string literal.
- `big_number_value_of` (XT-038): `BigDecimal.valueOf(` / `BigInteger.valueOf(` with a numeric literal.
- `driver_manager` (XT-046): `DriverManager.getConnection(`.
The rest of the catalog is listed with its description and is not checked.

Details shared by the checks:
- Names come from the rule's `patterns`: the simple name of a listed class (`java.util.Date` -> `Date`, also matched fully qualified) and the listed `methods`, compared case-insensitively (the plugin lists them in lower case). A rule whose needed names are missing from `patterns` is not checked. `runWithNewBundle` is not a plugin constant: it is the one name the checker holds itself.
- "Directly followed" means the next token after the closing parenthesis of the call is `.name` (whitespace and line breaks allowed). Parentheses are matched on text with comments and string contents blanked.
- `where_then_filter` and `where_count` start at `.where(` or `.whereTypeIs(`. `where_count` needs a comparison operator (`==`, `!=`, `>`, `<`, `>=`, `<=`) and the literal `0` or `1` right after the counting member.
- `query_intersect` needs a reference (a `uses` line or a qualified name) to the package of a listed class (`gw.api.database.`).
- `big_number` reports only when the single argument is a numeric or string literal; `big_number_value_of` only for a numeric literal.
- The finding is `{rule_id, standard: null, level, line, match, message}` like the Cloud Assurance ones; `match` is the matched call text (e.g. `new Date()`, `.intersect(`), and in `message` the placeholders `#ref` and `{0}` become the matched member name and ` #loc` is removed.
- Every finding of a file is ordered by line, then rule id, across both rulesets.

### Interfaces
- CLI: `rules import <zip|dir>`; `rules list` shows the `studio` row; `rules check` on a Gosu file merges both rulesets (either one is enough for Gosu; Java still needs the Cloud Assurance ruleset).
- MCP: `check_code` result keeps `ruleset_version` and adds `studio_version` when Studio checks ran; `list_assurance_rules(language="gosu")` adds a `studio` section (version and inspections with `checked`); new tool `get_gosu_conventions()`.
- S5: `gosu_errors` in the ruleset (key -> message of `GosuErrorMessages.properties`) and MCP tool `lookup_gosu_error(text)`.
- S6: the two XSDs stored beside the ruleset and MCP tool / CLI to validate `.eti`, `.etx`, `.tti`, `.ttx` content.

## Tasks
- [ ] T1 (S2, S4) inline — Studio importer (directory -> ruleset with rules and conventions), store and CLI `rules import <dir>` / `rules list`, tests with synthetic jars, README.
- [ ] T2 (S3, S4) inline — Gosu text checks, merge into `rules check` / `check_code`, `list_assurance_rules` Studio section, `get_gosu_conventions`, skill + README, tests.
- [ ] T3 (S2-S4) inline — import the real Studio directory into the library and try the checks on real Gosu files of a center.
- [ ] T4 (S5) inline — Gosu compiler message catalog and `lookup_gosu_error`.
- [ ] T5 (S6) inline — metadata XSD validation tool.
- [ ] T6 (S7) inline + user — run the Cloud Assurance check over one center and compare with the user's IntelliJ plugin run.

## Log
- L1 (user, 2026-12-06): "abrí ContactManager, y en la parte de plugins se ven 3 relacionados a Guidewire (Guidewire Inspections, Guidewire Studio y OS Gosu), podemos buscar ahi los plugins (C:\gw\santaluc\contactmanager)? me gustaría que los analises y veas la factibilidad de importarlos para mejorar el MCP. Ya que estamos busquemos lo mismo en los otros centers por si hay alguna diferencia."
- L2 (analysis, 2026-12-06): three plugins mapped (`ij-studio-extras`, `ij-studio`, `ij-gosu`) plus `internal-api-idea-plugin` (checks the `@gw.lang.InternalAPI` annotation at run time, no table). 69 `localInspection` (49 + 12 + 8); no `CPD-`/`JPD-` id anywhere; ids are `XT-001`..`XT-049` and `GS-nnn`. `pcfschema-50.7.9.jar` holds compiled classes only. The four applications ship byte-identical jars.
- L3 (user, 2026-12-06): "bueno, avancemos primero con todo esto, empezando por los primeros 3, pero cuando terminemos con todo, me gustaría que valides por tu cuenta cloud assurance en alguno de los centers, y yo ejecuto el plugin desde intellij y comparamos resultados, te parece?"
