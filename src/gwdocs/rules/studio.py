"""Read a Guidewire Studio plugins directory into the parts of the `studio` ruleset.

The inspections of the Guidewire Inspections (`ij-studio-extras`), Guidewire Studio (`ij-studio`) and OS Gosu
(`ij-gosu`) plugins become rules; the Gosu and Java code style, live templates, file templates and formatter
samples become `conventions`; the default-locale Gosu compiler messages of the OS Gosu plugin become `gosu_errors`;
the metadata schemas of the Guidewire Studio plugin are returned as bytes to be stored beside the ruleset.
Given the application directory, `parse_pcf_schema` also reads its PCF schema (`modules/pcf.xsd`) and product.
Only resource files and the string constants of class files are read; every jar is opened in place and nothing is
extracted, so entry names never become file system paths.
"""

import hashlib
import re
import xml.etree.ElementTree as ET
import zipfile
from fnmatch import fnmatchcase
from pathlib import Path, PurePosixPath

from gwdocs.rules.classfile import read_class_strings
from gwdocs.rules.plugin import DEFAULT_LEVEL, RulesError, _entries, _parse_xml, _read, _text, html_to_text, read_properties

EXTRAS = "ij-studio-extras"
PLUGINS = (EXTRAS, "ij-studio", "ij-gosu")
GOSU_PLUGIN = "ij-gosu"
STUDIO_PLUGIN = "ij-studio"
CODE_STYLE_JAR = "gradle-plugins/ij-studio-gradle-plugins.jar"
CODE_STYLE_FILE = "idea/codeStyles/Project.xml"
ID_CLASS_SUFFIX = "InspectionID"
IMPORT_LAYOUT = "IMPORT_LAYOUT_TABLE"
GOSU_ERRORS_FILE = "GosuErrorMessages.properties"
MISSING_GOSU_ERRORS = f"Gosu compiler messages ({GOSU_ERRORS_FILE}) not found"
METADATA_DIR = "com/guidewire/studio/metadata"
SCHEMA_SUFFIX = ".xsd"
MISSING_SCHEMAS = f"metadata schemas ({METADATA_DIR}/*{SCHEMA_SUFFIX}) not found"
PCF_SCHEMA_FILE = "pcf.xsd"
PCF_SCHEMA = f"modules/{PCF_SCHEMA_FILE}"
PRODUCT_PROPERTIES = "modules/configuration/product.properties"
PROJECT_VERSION = "project-version.properties"
PCF_NOT_STORED = f"PCF schema {PCF_SCHEMA} not stored: no valid product.name in {PRODUCT_PROPERTIES}"

# The text check of a rule, by the simple name of its implementation class without `Inspection`.
CHECKS = {
    "UseOfNewDate": "new_date",
    "WhereWithLimitingFunction": "where_then_filter",
    "CollectionWhereCountEqualsOneOrZero": "where_count",
    "SelectWithLimitingFunctions": "select_then_filter",
    "QueryWithIntersect": "query_intersect",
    "NewEntityBundleImpl": "new_entity_bundle",
    "ExplicitCommit": "explicit_commit",
    "BigDecimalInstantiation": "big_number",
    "BigDecimalValueOf": "big_number_value_of",
    "GosuDriverManagerGetConnection": "driver_manager",
    "RedundantSemicolon": "redundant_semicolon",
    "LineLength": "line_length",
    "PrivateVarNameFormat": "private_var_name",
}

_VERSION = re.compile(r"[0-9A-Za-z][0-9A-Za-z._-]*")
_TITLE_ID = re.compile(r"\s*([A-Z]{2,}-\d+)\s*:\s*(.*)", re.DOTALL)
_RULE_ID = re.compile(r"[A-Z]{2,}-\d+")
_IDENT = r"[A-Za-z_$][\w$]*"
_IDENTIFIER = re.compile(_IDENT)
_QUALIFIED_CLASS = re.compile(rf"(?:{_IDENT}\.)+[A-Z][\w$]*")
_SCHEMA_NAME = re.compile(rf"[\w-][\w.-]*{re.escape(SCHEMA_SUFFIX)}")
# A product name becomes a directory name: ASCII letters, digits, `_`, `-` and `.`, never starting or ending with `.`.
PRODUCT_NAME = re.compile(r"[A-Za-z0-9_-](?:[A-Za-z0-9_.-]*[A-Za-z0-9_-])?")


def plugins_dir(directory: Path) -> Path | None:
    """The plugins directory of an application directory, its `studio/` directory or the plugins directory itself."""
    for candidate in (directory / "studio" / "plugins", directory / "plugins", directory):
        if (candidate / EXTRAS / "lib").is_dir():
            return candidate
    return None


class _Jar:
    """A jar opened in place: its name relative to the plugins directory, digest and safe entries."""

    def __init__(self, plugins: Path, path: Path, label: str, warnings: list[str]):
        self.name = path.relative_to(plugins).as_posix()
        self.label = label
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for block in iter(lambda: stream.read(1 << 20), b""):
                digest.update(block)
        self.sha256 = digest.hexdigest()
        self.archive = zipfile.ZipFile(path)
        self.entries = _entries(self.archive, "jar", warnings)

    def read(self, entry: str) -> bytes:
        return _read(self.archive, self.entries[entry], self.label)

    def close(self) -> None:
        self.archive.close()


class _Plugin:
    """The jars of one plugin directory; the jar holding `META-INF/plugin.xml` is read first."""

    def __init__(self, directory: str, jars: list[_Jar], label: str, warnings: list[str]):
        self.directory = directory
        self.label = label
        self.warnings = warnings
        holders = [jar for jar in jars if "META-INF/plugin.xml" in jar.entries]
        own = [jar for jar in holders if PurePosixPath(jar.name).name.startswith(f"{directory}-")]
        self.main = (own or holders or [None])[0]
        self.jars = ([self.main] if self.main else []) + [jar for jar in jars if jar is not self.main]
        self.files: dict[str, _Jar] = {}
        for jar in self.jars:
            for entry in jar.entries:
                self.files.setdefault(entry, jar)
        self._bundles: dict[str, dict[str, str] | None] = {}

    def read(self, entry: str) -> bytes:
        return self.files[entry].read(entry)

    def text(self, entry: str) -> str | None:
        return _text(self.read(entry)) if entry in self.files else None

    def matching(self, pattern: str) -> list[str]:
        return sorted(entry for entry in self.files if fnmatchcase(entry, pattern))

    def in_directory(self, parent: str, suffix: str) -> list[str]:
        """Entries directly in a directory whose path ends with `parent`, with the given file suffix."""
        found = []
        for entry in self.files:
            folder = PurePosixPath(entry).parent.as_posix()
            if entry.endswith(suffix) and (folder == parent or folder.endswith(f"/{parent}")):
                found.append(entry)
        return sorted(found)

    def root(self) -> ET.Element | None:
        if self.main is None:
            return None
        try:
            return _parse_xml(self.main.read("META-INF/plugin.xml"))
        except ET.ParseError as exc:
            raise RulesError(f"{self.label}: invalid META-INF/plugin.xml in {self.main.name}: {exc}") from None

    def bundle(self, name: str | None) -> dict[str, str]:
        if not name:
            return {}
        if name not in self._bundles:
            entry = f"{name.replace('.', '/')}.properties"
            text = self.text(entry)
            if text is None:
                self.warnings.append(f"{self.directory}: bundle {entry} not found")
                self._bundles[name] = None
            else:
                self._bundles[name] = {key: value for key, value in read_properties(text) if key is not None}
        return self._bundles[name] or {}

    def bundle_keys(self) -> set[str]:
        return {key for values in self._bundles.values() if values for key in values}

    def class_strings(self, entry: str) -> list[str]:
        try:
            return read_class_strings(self.read(entry))
        except ValueError as exc:
            self.warnings.append(f"{self.directory}: cannot read {entry} ({exc})")
            return []


def _open_jar(plugins: Path, path: Path, label: str, warnings: list[str], opened: list[_Jar]) -> _Jar | None:
    try:
        jar = _Jar(plugins, path, label, warnings)
    except (zipfile.BadZipFile, zipfile.LargeZipFile, ValueError):
        warnings.append(f"skipped {path.relative_to(plugins).as_posix()}: not a zip file")
        return None
    opened.append(jar)
    return jar


def _open_plugin(plugins: Path, directory: str, label: str, warnings: list[str], opened: list[_Jar]) -> _Plugin | None:
    lib = plugins / directory / "lib"
    if not lib.is_dir():
        return None
    jars = [_open_jar(plugins, path, label, warnings, opened) for path in sorted(lib.glob("*.jar")) if path.is_file()]
    return _Plugin(directory, [jar for jar in jars if jar], label, warnings)


def _inspection_ids(plugin: _Plugin) -> dict[str, str]:
    """Implementation class simple name -> id, from the string constants of the `*InspectionID` classes."""
    ids: dict[str, str] = {}
    for entry in plugin.matching("*.class"):
        if not PurePosixPath(entry).stem.endswith(ID_CLASS_SUFFIX):
            continue
        strings = plugin.class_strings(entry)
        for name, value in zip(strings, strings[1:]):
            if _RULE_ID.fullmatch(value) and not _RULE_ID.fullmatch(name):
                ids.setdefault(name, value)
    return ids


def _patterns(plugin: _Plugin, implementation: str) -> dict:
    """`classes` and `methods` from the string constants of the implementation class and its inner classes."""
    path = implementation.replace(".", "/")
    entries = [f"{path}.class"] if f"{path}.class" in plugin.files else []
    entries += plugin.matching(f"{path}$*.class")
    keys = plugin.bundle_keys()
    found: dict[str, list[str]] = {"classes": [], "methods": []}
    for entry in entries:
        for text in plugin.class_strings(entry):
            if text in keys:
                continue
            kind = "classes" if _QUALIFIED_CLASS.fullmatch(text) else "methods" if _IDENTIFIER.fullmatch(text) else None
            if kind and text not in found[kind]:
                found[kind].append(text)
    return {key: values for key, values in found.items() if values}


def _rules(plugin: _Plugin, root: ET.Element, ids: dict[str, str]) -> list[dict]:
    name = (root.findtext("name") or "").strip() or plugin.directory
    rules = []
    for element in root.iter("localInspection"):
        implementation = element.get("implementationClass", "")
        simple = implementation.rsplit(".", 1)[-1]
        base = simple.removesuffix("Inspection")
        short_name = element.get("shortName") or base
        bundle = plugin.bundle(element.get("bundle"))
        group_bundle = plugin.bundle(element.get("groupBundle")) if element.get("groupBundle") else bundle
        key = element.get("key")
        title = bundle.get(key) if key else element.get("displayName")
        match = _TITLE_ID.fullmatch(title or "")
        if match:
            rule_id, title = match[1], match[2].strip()
        else:
            rule_id = ids.get(simple) or ids.get(base) or short_name
        prefix = f"{key}." if key else None
        messages = {k.removeprefix(prefix): html_to_text(v) for k, v in bundle.items() if prefix and k.startswith(prefix)}
        description = plugin.text(f"inspectionDescriptions/{short_name}.html")
        check = CHECKS.get(base)
        rules.append(
            {
                "id": rule_id,
                "short_name": short_name,
                "title": title,
                "plugin": name,
                "group": group_bundle.get(element.get("groupKey")) if element.get("groupKey") else element.get("groupName"),
                "language": element.get("language"),
                "level": element.get("level") or DEFAULT_LEVEL,
                "enabled_by_default": element.get("enabledByDefault", "false").strip().casefold() == "true",
                "description": html_to_text(description) if description else "",
                "message": messages.get("error"),
                "messages": messages,
                "standard": None,
                "applies_to": [],
                "check": check,
                "patterns": _patterns(plugin, implementation) if check else {},
            }
        )
    return rules


def _import_layout(option: ET.Element) -> list[str]:
    layout = []
    for item in option.iter():
        if item.tag == "emptyLine":
            layout.append("")
        elif item.tag == "package":
            name = item.get("name", "")
            entry = f"{name}.*" if name else "*"
            layout.append(f"static {entry}" if item.get("static", "").casefold() == "true" else entry)
    return layout


def _code_style_section(section: ET.Element, target: dict) -> None:
    for child in section:
        if child.tag == "option":
            if child.get("name") == IMPORT_LAYOUT:
                target.setdefault("import_layout", []).extend(_import_layout(child))
            elif child.get("name") and child.get("value") is not None:
                target.setdefault("options", {})[child.get("name")] = child.get("value")
        elif child.tag == "indentOptions":
            for option in child.iter("option"):
                if option.get("name") and option.get("value") is not None:
                    target.setdefault("indent", {})[option.get("name")] = option.get("value")


def _section_language(element: ET.Element) -> str | None:
    if element.tag == "JavaCodeStyleSettings":
        return "java"
    if element.tag == "gosu-code-style-settings":
        return "gosu"
    if element.tag == "codeStyleSettings":
        language = (element.get("language") or "").casefold()
        return language if language in ("java", "gosu") else None
    return None


def code_style(data: bytes) -> dict:
    """The Gosu and Java sections of a `Project.xml` code style: `options`, `indent` and `import_layout`."""
    sections: dict[str, dict] = {"gosu": {}, "java": {}}
    root = _parse_xml(data)
    for scheme in root.iter("code_scheme"):
        for element in scheme:
            language = _section_language(element)
            if language:
                _code_style_section(element, sections[language])
    return {language: {key: section[key] for key in ("options", "indent", "import_layout") if section.get(key)} for language, section in sections.items() if section}


def _live_templates(plugin: _Plugin) -> list[dict]:
    templates = []
    for entry in plugin.in_directory("liveTemplates", ".xml"):
        if not entry.startswith("liveTemplates/"):
            continue
        try:
            root = _parse_xml(plugin.read(entry))
        except ET.ParseError as exc:
            plugin.warnings.append(f"{plugin.directory}: skipped {entry}: {exc}")
            continue
        bundle = plugin.bundle(root.get("resource-bundle")) if root.get("resource-bundle") else {}
        for template in root.iter("template"):
            description = template.get("description")
            if description is None and template.get("key"):
                description = bundle.get(template.get("key"))
            templates.append(
                {
                    "name": template.get("name"),
                    "description": description or "",
                    "text": template.get("value", ""),
                    "variables": [variable.get("name") for variable in template.iter("variable") if variable.get("name")],
                }
            )
    return templates


def _named_texts(plugin: _Plugin, entries: list[str], suffix: str) -> dict[str, str]:
    texts = {}
    for entry in entries:
        texts.setdefault(PurePosixPath(entry).name.removesuffix(suffix), _text(plugin.read(entry)))
    return texts


def _conventions(gosu: _Plugin | None, style: _Jar | None, warnings: list[str]) -> dict:
    conventions: dict = {"code_style": {}, "live_templates": [], "file_templates": {}, "formatter_samples": {}}
    if style is not None:
        if CODE_STYLE_FILE in style.entries:
            try:
                conventions["code_style"] = code_style(style.read(CODE_STYLE_FILE))
            except ET.ParseError as exc:
                warnings.append(f"code style: invalid {CODE_STYLE_FILE} in {style.name}: {exc}")
        else:
            warnings.append(f"code style: no {CODE_STYLE_FILE} in {style.name}")
    if gosu is not None:
        conventions["live_templates"] = _live_templates(gosu)
        templates = [entry for entry in gosu.in_directory("fileTemplates/internal", ".ft") if entry.startswith("fileTemplates/")]
        conventions["file_templates"] = _named_texts(gosu, templates, ".ft")
        conventions["formatter_samples"] = _named_texts(gosu, gosu.in_directory("formatter/samples", ".txt"), ".txt")
    return conventions


def _gosu_errors(gosu: _Plugin, warnings: list[str]) -> dict[str, str]:
    """`{key: message}` of the default-locale compiler messages, found by file name in any directory of the plugin jars."""
    entries = sorted(entry for entry in gosu.files if PurePosixPath(entry).name == GOSU_ERRORS_FILE)
    if not entries:
        warnings.append(MISSING_GOSU_ERRORS)
        return {}
    return {key: value for key, value in read_properties(gosu.text(entries[0])) if key is not None}


def _schemas(studio: _Plugin, warnings: list[str]) -> dict[str, bytes]:
    """`{file name: bytes}` of the `*.xsd` files directly in the metadata directory of the Guidewire Studio plugin jars;
    only plain file names are kept, so they can be written as files."""
    found = sorted(entry for entry in studio.files if PurePosixPath(entry).parent.as_posix() == METADATA_DIR and entry.endswith(SCHEMA_SUFFIX))
    entries = [entry for entry in found if _SCHEMA_NAME.fullmatch(PurePosixPath(entry).name)]
    warnings.extend(f"metadata schema {PurePosixPath(entry).name!r} skipped: unsupported file name" for entry in found if entry not in entries)
    if not entries:
        warnings.append(MISSING_SCHEMAS)
        return {}
    return {PurePosixPath(entry).name: studio.read(entry) for entry in sorted(entries)}


def _properties(path: Path) -> dict[str, str]:
    try:
        data = path.read_bytes()
    except OSError:
        return {}
    return {key: value for key, value in read_properties(_text(data)) if key is not None}


def parse_pcf_schema(directory) -> tuple[dict | None, list[str]]:
    """`({product, product_code, app_version, data}, warnings)` of the PCF schema of an application directory (the one
    holding `modules/` and `studio/`): `data` is the bytes of `modules/pcf.xsd`, `product` and `product_code` come from
    `product.name` and `product.code` of `modules/configuration/product.properties` and `app_version` from
    `project-version` of `project-version.properties` (None when absent). `(None, [])` for the `studio/` or plugins
    directory and for an application without `modules/pcf.xsd`; `(None, [warning])` when the product name is missing or
    not usable as a directory name."""
    directory = Path(directory)
    if not directory.is_dir() or plugins_dir(directory) != directory / "studio" / "plugins":
        return None, []
    schema = directory.joinpath(*PCF_SCHEMA.split("/"))
    if not schema.is_file():
        return None, []
    product = _properties(directory.joinpath(*PRODUCT_PROPERTIES.split("/")))
    name = product.get("product.name", "").strip()
    if not PRODUCT_NAME.fullmatch(name):
        return None, [PCF_NOT_STORED]
    try:
        data = schema.read_bytes()
    except OSError as exc:
        return None, [f"PCF schema {PCF_SCHEMA} not stored: cannot read it ({exc.strerror or exc})"]
    version = _properties(directory / PROJECT_VERSION).get("project-version", "").strip()
    return {"product": name, "product_code": product.get("product.code", "").strip() or None, "app_version": version or None, "data": data}, []


def parse_studio(directory, label: str | None = None) -> dict:
    """`{version, rules, conventions, gosu_errors, schemas, sources, warnings}` from a Studio application, `studio/` or
    plugins directory; `schemas` maps each metadata schema file name to its bytes and `sources` each jar read (relative
    to the plugins directory) to its sha256. Raises RulesError for a directory without the Guidewire Inspections plugin."""
    directory = Path(directory)
    label = label or str(directory)
    if not directory.is_dir():
        raise RulesError(f"{label}: not a directory")
    not_studio = RulesError(f"{label}: not a Guidewire Studio directory (no plugins/{EXTRAS}/lib/*.jar with a plugin.xml)")
    plugins = plugins_dir(directory)
    if plugins is None:
        raise not_studio
    warnings: list[str] = []
    opened: list[_Jar] = []
    try:
        loaded = {}
        for name in PLUGINS:
            plugin = _open_plugin(plugins, name, label, warnings, opened)
            if plugin is None or plugin.main is None:
                if name == EXTRAS:
                    raise not_studio
                if plugin is None:
                    warnings.append(f"plugin {name} not found")
                elif plugin is not None:
                    warnings.append(f"plugin {name}: no lib/*.jar with a META-INF/plugin.xml")
                continue
            loaded[name] = plugin
        extras_root = loaded[EXTRAS].root()
        version = (extras_root.findtext("version") or "").strip()
        if not _VERSION.fullmatch(version):
            raise RulesError(f"{label}: invalid or missing <version> in {loaded[EXTRAS].main.name}: {version!r}")
        ids = _inspection_ids(loaded[EXTRAS])
        rules = []
        for name, plugin in loaded.items():
            root = extras_root if name == EXTRAS else plugin.root()
            rules.extend(_rules(plugin, root, ids))
        style = None
        style_path = plugins / CODE_STYLE_JAR
        if style_path.is_file():
            style = _open_jar(plugins, style_path, label, warnings, opened)
        else:
            warnings.append(f"code style ({CODE_STYLE_JAR}) not found")
        conventions = _conventions(loaded.get(GOSU_PLUGIN), style, warnings)
        gosu_errors = _gosu_errors(loaded[GOSU_PLUGIN], warnings) if GOSU_PLUGIN in loaded else {}
        schemas = _schemas(loaded[STUDIO_PLUGIN], warnings) if STUDIO_PLUGIN in loaded else {}
        sources = {jar.name: jar.sha256 for jar in opened}
    finally:
        for jar in opened:
            jar.close()
    return {"version": version, "rules": rules, "conventions": conventions, "gosu_errors": gosu_errors, "schemas": schemas, "sources": sources, "warnings": warnings}
