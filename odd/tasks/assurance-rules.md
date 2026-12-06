# Feature: assurance-rules — Guidewire Cloud Assurance rules in the MCP

Import each release of the Guidewire Cloud Assurances IntelliJ plugin as a versioned, data-only ruleset and expose it to the agent so generated Guidewire code (xCenters and Integration Gateway) is checked against it. Branch `feat/hardening-deps`.
The plugin content is licensed: rulesets live under the gitignored library, and the repository holds no Guidewire rule data (tests build synthetic plugin zips).

## Specs
- S1. User request: "existe un plugin en GW que se usa para validar los cloud assurance y el código según los estándares de GW. Normalmente sale una nueva versión del plugin cada vez que sale una nueva versión de GW. Podemos analizarla como para tomar esa lógica y sumarla al mcp a la hora de generar código para GW? el plugin es util tanto como para los xCenters como para las IGs." Sample: `/mnt/c/gw/docs/Qusar/CloudAssurancesPlugin-Java-2026.07.4.270.zip`.
- S2. User choice "Import + tools + skill (recomendado)": "Comando `gwdocs rules import`, tools para listar reglas y `check_code`, y la skill las usa al generar código."
- S3. User choice "Leer constantes de texto de los .class": "Extraigo solo los strings (nombres de clases prohibidas), sin descompilar la lógica del plugin."
- S4. Stated limit: "`check_code` sería un chequeo por imports y nombres calificados, no el análisis de tipos que hace IntelliJ; no reemplaza al plugin, pero evita generar código que ya nace en infracción."

## Design
### Plugin zip layout (2026.07.4.270)
- `lib/cloud-assurances-plugin-<language>-<version>.jar` (language `java`, version `2026.07.4.270` come from this file name; `plugin.xml` holds a placeholder version) and `profiles/*.xml` (`<inspection_tool class="<shortName>" level="ERROR|WARNING" enabled="true"/>`).
- Inside the jar: `META-INF/plugin.xml` (`<localInspection implementationClass=... key="jpd001.name" language="JAVA" .../>`, preceded by a `<!-- JPD-001 -->` comment), `inspectionDescriptions/<ShortName>.html` (ShortName = implementation class simple name without `Inspection`), `com/guidewire/assurances/inspections/InspectionsBundle.properties` (`jpdNNN.name`, `cpdNNN.name`, `cpdNNN.error`, ...), `nameValue/nameValue.properties`.
- `nameValue.properties`: lines before the comment `#above here are Guidewire internal packages` map an internal class or member (`a.b.C`, `a.b.C.method()`, `entity.X.Field`) to its replacement text (`none` = no replacement); after it: `pipe.delimited.crypto.classes.N`, `pipe.delimited.crypto.package.N`, `pipe.delimited.mock.*`, `restapihandler.disallowed.import`, `valid.camel.logger`, `valid.camel.router.class` (pipe-delimited values).
- String constants of these class files (constant pool `CONSTANT_String` entries only; no bytecode is read):
  - `api/service/util/JDBCUsageValidator.class` -> JDBC classes and package prefixes (entries ending in `.`).
  - `api/service/util/FileSystemUsageValidator.class` -> file-system classes, plus a method-name regex that applies to `gw.pl.util.FileUtil`.
  - `api/service/util/KeyStoreUsageValidator.class` -> keystore classes.
  - `api/service/util/LocalEnvGuardValidator.class` -> the local-environment guard regex.
  - `inspections/language/JavaMultithreadingInspection.class` -> multithreading classes; `inspections/language/JavaMultithreadingVisitor.class` -> `parallel()`.
  - `inspections/language/JavaGwLoggerInspection.class` -> allowed loggers (`gw.api.ig.logging.GwLogger`, `com.guidewire.connect.core.logging.GeneralLogger`), disallowed logger classes and print calls (`System.out.print`, `System.err.print`, `printStackTrace`).
  - `inspections/disallowed/JavaCryptographyUsageVisitor.class` -> Camel route markers (`("crypto:encrypt`, `.pgp(`, ...).
  Only strings shaped like a qualified name, a package prefix, a call marker or a regex are kept per rule; anything else is dropped. A missing class file leaves that rule with its description only and the import reports it.

### Ruleset (as implemented in T1)
`<library>/rules/<language>/<version>/ruleset.json` (+ `source.zip` copy): `{schema: 1, plugin_id, language, version, imported_at, source_sha256, rules, reference_rules, internal_api, settings, warnings}`. Public API in `gwdocs.rules`: `import_plugin(zip_path, library)`, `current_ruleset(library, language) -> dict | None`, `list_rulesets(library)`, `read_ruleset(path)`, `RulesError(ValueError)`.
- `rules[]` (the inspections of this plugin): `{id, short_name, title, message, messages: {suffix: text}, standard, level, description, applies_to, check, patterns}`. `check` is one of `jdbc`, `file_system`, `keystore`, `multithreading`, `logger`, `cryptography`, `internal_api` or null. `applies_to` is `["IntegrationGateway"]` for the logger rule, else empty (all products). `patterns` holds only the non-empty keys among `classes`, `packages` (ending in `.`), `markers`, `allowed`, `method_regex: {class: regex on the method name}` and `guard_regexes: [regex]`.
- `reference_rules[]`: every other `cpdNNN`/`jpdNNN` key in the bundle: `{id, title, messages, checked: false}` (their logic is not in this plugin).
- `internal_api`: `{key: {"replacement": text | null, "level": "WARNING" | "ERROR", "remove"?: true}}`; keys are `a.b.C`, `a.b.C.method()` or `entity.X.Field`. The internal-API rule's `messages` carry the wording per case (`fix.with`, `remove`, `no.fix`, `notexist`).
- `settings`: any of `valid_camel_logger`, `valid_camel_router_class`, `rest_handler_disallowed_imports`, `mock_packages`, `mock_classes`, `mock_annotations`, `mock_disallowed_packages`, `mock_disallowed_classes`.
- The current ruleset of a language is the last imported one (same rule as documents).

### Checker (text-based, S4)
Input: source text, language (`java` or `gosu`), optional product and file path. Comments are removed before matching; line numbers refer to the original text.
- References = `import x.y.Z;` / `import static x.y.Z.m;` / Gosu `uses x.y.Z`, fully qualified names in code, and simple names of imported classes (and of `java.lang.*` classes listed by a rule, e.g. `Runnable`).
- JDBC, cryptography, keystore, multithreading: a reference to a listed class or under a listed package is a finding; multithreading also flags `.parallel()` and cryptography the Camel markers.
- File system: import lines themselves are not findings. For a listed class without a `method_regex`, any use of its simple name after importing it (or of its fully qualified name) is a finding, e.g. `new SimpleName(`. For a class with a `method_regex`, only static-style calls `SimpleName.method(` (or fully qualified) whose method name matches the regex are findings; calls through a variable are out of reach of a text check. Nothing is reported inside the block of an `if` whose condition matches one of `guard_regexes` and contains none of `!`, `||`, ` not ` or ` or `, nor when the path contains `/src/test/`.
- Internal API: a reference that is a key of `internal_api` (a class; `Class.method()` when the class is referenced and `.method(` is called; member keys such as `entity.X.Field` only in their literal dotted form) reports with the entry's level: the replacement when there is one (`fix.with` wording), "must be removed" when `remove` is set, otherwise "no replacement yet" (`no.fix`). Other references under `com.guidewire.` or `gw.internal.` report "internal package without a known replacement" (`notexist`) at WARNING. A class that the logger rule allows is never reported as an internal package.
- GwLogger rule: only when product is `IntegrationGateway` or not given; flags disallowed logger classes and print calls.
- A finding: `rule_id`, `standard`, `level`, `line`, `match`, `message`, optional `replacement`. The result also names the ruleset version and states the S4 limit.

### Interfaces
- CLI: `gwdocs rules import <zip>`, `gwdocs rules list [--json]`, `gwdocs rules check <file> [--language java|gosu] [--product P] [--json]` (exit 0 without findings, 1 with findings or on error). Errors use the CLI's `error: ...` convention.
- MCP tools: `list_assurance_rules(language?)`, `check_code(code, language, product?, path?)`, `lookup_internal_api(symbol)` (exact key, then keys of the same class). Without an imported ruleset they return a tool error telling the user to run `gwdocs rules import`.
- Skill `skills/guidewire-docs/SKILL.md` and README: consult the rules before generating Guidewire code and run `check_code` on generated Java or Gosu before presenting it.

## Tasks
- [x] T1 (S1-S3) worker — `gwdocs.rules` importer (zip -> ruleset.json, class-constant reader), storage/current-version lookup, CLI `rules import` and `rules list`, tests with synthetic zips, README. Commit: 09bdf83
- [x] T2 (S2, S4) worker + inline — checker, CLI `rules check`, MCP tools, skill + README, tests. Commit: (this commit)
- [x] T3 (S1) inline — import the real plugin zip into the library and check real Java samples through the MCP service. Commit: n/a (library is gitignored)

## Log
- L1 (user, 2026-12-06): "por otra parte, existe un plugin en GW que se usa para validar los cloud assurance y el código según los estándares de GW. Normalmente sale una nueva versión del plugin cada vez que sale una nueva versión de GW. Podemos analizarla como para tomar esa lógica y sumarla al mcp a la hora de generar código para GW? el plugin es util tanto como para los xCenters como para las IGs.\n\n'/mnt/c/gw/docs/Qusar/CloudAssurancesPlugin-Java-2026.07.4.270.zip'"
- L2 (user answers, 2026-12-06): "¿Cómo querés sumar las reglas de Cloud Assurance al MCP? — Import + tools + skill (recomendado)"; "Las listas de JDBC, file system, multithreading y keystore están dentro de los .class. ¿Cómo las obtengo? — Leer constantes de texto de los .class"
- L3 (analysis, 2026-12-06): the Java plugin holds 7 inspections (JPD-001, 029, 078, 084, 090, 118, 121), 489 internal-API replacement entries and about 60 CPD rule names whose logic lives in the sibling Gosu plugin (not provided). Only resource files and class string constants were read.
- L4 (evidence, T1): worker test-first, RED `ModuleNotFoundError` then 13 failing for the corrections -> 25 tests passing; fast suite 213 passed / 13 skipped; ruff clean. Real plugin imported into a scratch library (`spike/out/rules-probe`): 7 rules each with its `check`, 55 reference rules, 488 internal-API entries (260 with a replacement, 216 without, 12 to remove), 0 warnings; file-system rule got 4 method regexes and 2 guard regexes, logger rule allows 2 classes and lists 5.
- L5 (evidence, T2): worker test-first, RED `ImportError: cannot import name 'LIMITS'` -> 24 checker/CLI tests and 6 MCP tool tests passing. Parent then tried the real ruleset and found the message placeholders wrong (`{0}` is the matched element, `{1}` the replacement): RED 1 failing -> GREEN, fixtures moved to `{1}`. Fast suite 244 passed / 13 skipped; ruff clean.
- L6 (evidence, T3): real plugin imported into the library (`library/rules/java/2026.07.4.270`, 0 warnings). `gwdocs rules check` on a scratch IG route (`spike/out/rules-probe/samples/OrderRoute.java`, `--product IntegrationGateway`): 23 findings, exit 1 — JDBC, keystore, cipher, Camel `crypto:`/`.pgp(` markers, `Callable`/`Runnable`/`.parallel()`, slf4j logger, `System.out`, `printStackTrace`, internal class and `Class.method()` with their replacements, an unknown `com.guidewire.` class; `new File(..)` and `dir.exists()` not reported while `File.createTempFile` is; the `if (isLocalEnv())` block is suppressed and the `if (!isLocalEnv())` one is not; a mention inside a comment is ignored. With `--product PolicyCenter` the logger rule is skipped. A clean class: `no findings`, exit 0. `RulesService` on the real library: list = 7 rules + 55 reference rules in about 10 kB; lookup returns the replacement; Gosu `uses java.sql.Connection` is reported. The running MCP server only gets the new tools after a restart.
