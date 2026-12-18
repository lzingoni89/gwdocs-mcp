"""Read a Guidewire Cloud Assurances plugin zip into a data-only ruleset.

Only resource files (plugin.xml, inspection descriptions, the message bundle, nameValue.properties, the
inspection profiles) and the string constants of a few class files are read. Every zip entry is read in
memory: nothing is extracted, so entry names never become file system paths.
"""

import io
import re
import xml.etree.ElementTree as ET
import zipfile
from html.parser import HTMLParser
from pathlib import PurePosixPath

from gwdocs.rules.classfile import read_class_strings

DEFAULT_LEVEL = "WARNING"
INTERNAL_MARKER = "above here are guidewire internal packages"
CONNECT_LOGGER_PREFIX = "com.guidewire.connect."
ERROR_SUFFIX = ":ERROR"
LOGGER_PRODUCTS = ["IntegrationGateway"]
MAX_ENTRY_BYTES = 256 << 20
JAR_PATTERN = "lib/cloud-assurances-plugin-<language>-<version>.jar"
INSURANCESUITE = "insurancesuite"

_JAR_NAME = re.compile(r"cloud-assurances-plugin-([a-z][a-z0-9]*)-([0-9A-Za-z][0-9A-Za-z._-]*)\.jar")
_SUITE_JAR_NAME = re.compile(r"cloud-assurances-plugin-(\d[0-9A-Za-z._]*)-([0-9A-Za-z][0-9A-Za-z._-]*)\.jar")
_BUNDLE_KEY = re.compile(r"([a-z]{3})(\d{3,})\.(.+)")
_COMMENT_ID = re.compile(r"[A-Z]{2,}-\d+")
_STANDARD = re.compile(r"\bIS-[A-Z0-9]+-\d+\b")
_CRYPTO_KEY = re.compile(r"pipe\.delimited\.crypto\.(class|classes|package|packages)(?:\.(\d+))?")
_IDENT = r"[A-Za-z_$][\w$]*"
_QUALIFIED = re.compile(rf"{_IDENT}(?:\.{_IDENT})+")
_PACKAGE = re.compile(rf"(?:{_IDENT}\.)+")
_CAMEL_CALL = re.compile(r"[a-z][a-z0-9]*(?:[A-Z][a-z0-9]*)+")
_REGEX_CHARS = set("\\^$|*+?[")
_MESSAGE_KEY = re.compile(r"[cj]pd\d+\.")
_ALTERNATION = re.compile(r"\(.*\|.*\)")
_INDEXED_KEY = re.compile(r"(.+?)(?:\.(\d+))?")
_MOCK_KINDS = {"package": "packages", "packages": "packages", "class": "classes", "classes": "classes", "annotation": "annotations", "annotations": "annotations"}

# The other nameValue.properties lists kept as `settings`, in output order; scalar ones hold a single value.
SETTING_KEYS = (
    "valid_camel_logger",
    "valid_camel_router_class",
    "rest_handler_disallowed_imports",
    "mock_packages",
    "mock_classes",
    "mock_annotations",
    "mock_disallowed_packages",
    "mock_disallowed_classes",
)
_SCALAR_SETTINGS = {"valid.camel.logger": "valid_camel_logger", "valid.camel.router.class": "valid_camel_router_class"}
_LIST_SETTINGS = {"restapihandler.disallowed.import": "rest_handler_disallowed_imports", "restapihandler.disallowed.imports": "rest_handler_disallowed_imports"}

# The check an inspection performs, recognised from its short name (casefolded, letters and digits only).
CHECK_KEYWORDS = (
    ("jdbc", "jdbc"),
    ("filesystem", "file_system"),
    ("keystore", "keystore"),
    ("multithread", "multithreading"),
    ("logger", "logger"),
    ("crypto", "cryptography"),
    ("internal", "internal_api"),
    ("hiddenpackage", "internal_api"),
)

# Class files whose string constants hold each check's patterns, with the pattern kinds taken from each.
SOURCES = {
    "jdbc": [("api/service/util/JDBCUsageValidator", ("classes", "packages"))],
    "file_system": [
        ("api/service/util/FileSystemUsageValidator", ("classes", "packages", "method_regex")),
        ("api/service/util/LocalEnvGuardValidator", ("guard_regexes",)),
    ],
    "keystore": [("api/service/util/KeyStoreUsageValidator", ("classes", "packages"))],
    "multithreading": [
        ("inspections/language/JavaMultithreadingInspection", ("classes", "packages")),
        ("inspections/language/JavaMultithreadingVisitor", ("markers",)),
    ],
    "logger": [("inspections/language/JavaGwLoggerInspection", ("classes", "markers"))],
    "cryptography": [("inspections/disallowed/JavaCryptographyUsageVisitor", ("markers",))],
    # Its data is the top-level `internal_api` map.
    "internal_api": [],
}
PATTERN_KEYS = ("classes", "packages", "markers", "allowed", "method_regex", "guard_regexes")


class RulesError(ValueError):
    """An unusable plugin zip: the CLI prints it as `error: ...`."""


def _unsafe(name: str) -> bool:
    path = PurePosixPath(name.replace("\\", "/"))
    return path.is_absolute() or ".." in path.parts or bool(re.match(r"[A-Za-z]:", name))


def _open_zip(data: bytes, error: str) -> zipfile.ZipFile:
    try:
        return zipfile.ZipFile(io.BytesIO(data))
    except (zipfile.BadZipFile, zipfile.LargeZipFile, ValueError):
        raise RulesError(error) from None


def _read(archive: zipfile.ZipFile, info: zipfile.ZipInfo, label: str) -> bytes:
    if info.file_size > MAX_ENTRY_BYTES:
        raise RulesError(f"{label}: {info.filename} is larger than {MAX_ENTRY_BYTES >> 20} MiB")
    try:
        return archive.read(info)
    except (zipfile.BadZipFile, NotImplementedError, RuntimeError, ValueError, OSError) as exc:
        raise RulesError(f"{label}: cannot read {info.filename}: {exc}") from None


def _entries(archive: zipfile.ZipFile, kind: str, warnings: list[str]) -> dict[str, zipfile.ZipInfo]:
    entries = {}
    for info in archive.infolist():
        if _unsafe(info.filename):
            warnings.append(f"skipped unsafe {kind} entry {info.filename!r}")
        elif not info.is_dir():
            entries[info.filename] = info
    return entries


def _text(data: bytes) -> str:
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("latin-1")


# --- resource formats ------------------------------------------------------------------------------

_ESCAPES = {"t": "\t", "n": "\n", "r": "\r", "f": "\f"}


def _unescape(text: str) -> str:
    out, i = [], 0
    while i < len(text):
        char = text[i]
        if char == "\\" and i + 1 < len(text):
            nxt = text[i + 1]
            if nxt == "u" and re.fullmatch(r"[0-9a-fA-F]{4}", text[i + 2 : i + 6]):
                out.append(chr(int(text[i + 2 : i + 6], 16)))
                i += 6
                continue
            out.append(_ESCAPES.get(nxt, nxt))
            i += 2
            continue
        out.append(char)
        i += 1
    return "".join(out)


def _logical_lines(text: str):
    pending = None
    for line in text.splitlines():
        line = line.lstrip() if pending is not None else line
        if pending is None and line.lstrip()[:1] in ("#", "!"):
            yield line.lstrip()
            continue
        trailing = len(line) - len(line.rstrip("\\"))
        if trailing % 2:
            pending = (pending or "") + line[:-1]
            continue
        yield (pending or "") + line
        pending = None
    if pending is not None:
        yield pending


def read_properties(text: str) -> list[tuple[str | None, str]]:
    """Java `.properties` entries in file order as `(key, value)`; comment lines come as `(None, comment)`."""
    items: list[tuple[str | None, str]] = []
    for line in _logical_lines(text):
        stripped = line.lstrip()
        if not stripped:
            continue
        if stripped[0] in "#!":
            items.append((None, stripped[1:].strip()))
            continue
        i = 0
        while i < len(stripped) and stripped[i] not in "=: \t\f":
            i += 2 if stripped[i] == "\\" else 1
        key = stripped[:i]
        rest = stripped[i:].lstrip(" \t\f")
        if rest[:1] in ("=", ":"):
            rest = rest[1:].lstrip(" \t\f")
        items.append((_unescape(key), _unescape(rest)))
    return items


class _HtmlText(HTMLParser):
    BLOCKS = {"p", "div", "br", "ul", "ol", "li", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "table", "pre", "blockquote", "dl", "dt", "dd", "hr", "body", "html", "section"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "head"):
            self.hidden += 1
        elif tag == "li":
            self.parts.append("\n- ")
        elif tag in self.BLOCKS:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style", "head"):
            self.hidden = max(0, self.hidden - 1)
        elif tag in self.BLOCKS:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def html_to_text(markup: str) -> str:
    """Plain text of an inspection description: one line per block, list items as `- ` lines."""
    parser = _HtmlText()
    parser.feed(markup)
    parser.close()
    lines = (" ".join(line.split()) for line in "".join(parser.parts).split("\n"))
    return "\n".join(line for line in lines if line and line != "-")


def _parse_xml(data: bytes, with_comments: bool = False) -> ET.Element:
    parser = ET.XMLParser(target=ET.TreeBuilder(insert_comments=with_comments))
    return ET.fromstring(_text(data), parser=parser)


# --- string constants ------------------------------------------------------------------------------


def classify(text: str) -> str | None:
    """`package` (`a.b.`), `class` (`a.b.C`), `call` (`a.b.method`, `name()`, `.call(`, `camelCase`), `regex` or None.

    Message bundle keys (`jpd001.error`, `cpd002.fix.with.WARN`) are never patterns."""
    if not text or len(text) > 300 or _MESSAGE_KEY.match(text):
        return None
    if _PACKAGE.fullmatch(text):
        return "package"
    if _QUALIFIED.fullmatch(text):
        return "class" if text.rsplit(".", 1)[1][:1].isupper() else "call"
    if _REGEX_CHARS & set(text):
        try:
            re.compile(text)
            return "regex"
        except re.error:
            pass
    if any(char.isspace() for char in text):
        return None
    if "(" in text or _CAMEL_CALL.fullmatch(text):
        return "call"
    return None


def _is_method_regex(text: str) -> bool:
    if not (_ALTERNATION.search(text) or text.startswith(("^", "(?"))):
        return False
    try:
        re.compile(text)
    except re.error:
        return False
    return True


def _is_guard_regex(text: str) -> bool:
    return classify(text) == "regex" and "Local" in text and "!" not in text and "not" not in text


def _source_patterns(strings: list[str], roles: tuple[str, ...]) -> dict:
    """Patterns from a class file's ordered string constants. A class directly followed by a method-name regex
    (`method_regex` role) is limited to the matching methods; a class without one means any use."""
    patterns: dict = {}

    def add(key, value):
        values = patterns.setdefault(key, [])
        if value not in values:
            values.append(value)

    for position, text in enumerate(strings):
        kind = classify(text)
        following = strings[position + 1] if position + 1 < len(strings) else ""
        if kind == "class":
            if "classes" in roles:
                add("classes", text)
            if "method_regex" in roles and _is_method_regex(following):
                patterns.setdefault("method_regex", {}).setdefault(text, following)
        elif kind == "package" and "packages" in roles:
            add("packages", text)
        elif kind == "call" and "markers" in roles:
            add("markers", text)
        elif "guard_regexes" in roles and _is_guard_regex(text):
            add("guard_regexes", text)
    return patterns


def _merge_patterns(target: dict, extra: dict) -> None:
    for key, value in extra.items():
        if isinstance(value, list):
            values = target.setdefault(key, [])
            values.extend(item for item in value if item not in values)
        else:
            target.setdefault(key, value)


def _ordered(patterns: dict) -> dict:
    return {key: patterns[key] for key in PATTERN_KEYS if patterns.get(key)}


# --- plugin parts ----------------------------------------------------------------------------------


def check_of(short_name: str) -> str | None:
    """The check an inspection performs, from its short name; None when it is not a known one."""
    key = re.sub(r"[^a-z0-9]", "", short_name.casefold())
    return next((check for keyword, check in CHECK_KEYWORDS if keyword in key), None)


def _rule_id(key: str | None, comment: str | None, fallback: str) -> str:
    match = _BUNDLE_KEY.fullmatch(key or "")
    if match:
        return f"{match[1].upper()}-{match[2]}"
    found = _COMMENT_ID.search(comment or "")
    return found[0] if found else fallback


def _inspections(root: ET.Element) -> list[dict]:
    inspections, comment = [], None
    for element in root.iter():
        if element.tag is ET.Comment:
            comment = element.text
        elif element.tag in ("localInspection", "globalInspection"):
            impl = element.get("implementationClass", "")
            short_name = element.get("shortName") or impl.rsplit(".", 1)[-1].removesuffix("Inspection")
            key = element.get("key")
            prefix = key.rsplit(".", 1)[0] if key and "." in key else None
            inspections.append(
                {
                    "id": _rule_id(key, comment, short_name),
                    "short_name": short_name,
                    "prefix": prefix,
                    "bundle": element.get("bundle"),
                    "implementation": impl,
                    "language": element.get("language"),
                }
            )
            comment = None
    return inspections


def _find(entries: dict, *names: str, suffix: str | None = None) -> str | None:
    for name in names:
        if name in entries:
            return name
    if suffix:
        matches = sorted(name for name in entries if name == suffix or name.endswith("/" + suffix))
        return matches[0] if matches else None
    return None


def _bundle_groups(items) -> dict[str, dict[str, str]]:
    groups: dict[str, dict[str, str]] = {}
    for key, value in items:
        match = _BUNDLE_KEY.fullmatch(key or "")
        if match:
            groups.setdefault(f"{match[1]}{match[2]}", {})[match[3]] = value
    return groups


def _internal_entry(value: str) -> dict:
    """`{replacement, level}` of an internal-API value: a `:ERROR` suffix sets level ERROR, `none` means no
    replacement and `Remove` means no replacement with `remove: true`."""
    text, level = value.strip(), DEFAULT_LEVEL
    if text.endswith(ERROR_SUFFIX):
        text, level = text.removesuffix(ERROR_SUFFIX).strip(), "ERROR"
    entry: dict = {"replacement": text or None, "level": level}
    if text.casefold() == "none":
        entry["replacement"] = None
    elif text.casefold() == "remove":
        entry["replacement"] = None
        entry["remove"] = True
    return entry


def _name_values(items, warnings: list[str]) -> tuple[dict[str, dict], dict[str, str]]:
    """The internal-API map (entries above the marker comment, `.firstVersion` keys skipped) and the other lists."""
    internal, lists, after_marker = {}, {}, False
    for key, value in items:
        if key is None:
            after_marker = after_marker or INTERNAL_MARKER in value.casefold()
        elif after_marker:
            lists[key] = value
        else:
            internal[key] = value
    if not after_marker:
        warnings.append(f"nameValue.properties has no '#{INTERNAL_MARKER}' comment; pipe.delimited.*, restapihandler.* and valid.* keys were treated as lists")
        lists = {key: value for key, value in internal.items() if key.startswith(("pipe.delimited.", "restapihandler.", "valid."))}
        internal = {key: value for key, value in internal.items() if key not in lists}
    entries = {key: _internal_entry(value) for key, value in internal.items() if not key.endswith(".firstVersion")}
    return entries, lists


def _split(value: str) -> list[str]:
    return [part.strip() for part in value.split("|") if part.strip()]


def _setting_name(base: str) -> str | None:
    if base in _SCALAR_SETTINGS:
        return _SCALAR_SETTINGS[base]
    if base in _LIST_SETTINGS:
        return _LIST_SETTINGS[base]
    if base.startswith("pipe.delimited.mock."):
        *qualifiers, kind = base.split(".")[3:] or [""]
        kind = _MOCK_KINDS.get(kind)
        if kind and qualifiers in ([], ["disallowed"]):
            return f"mock_{'disallowed_' if qualifiers else ''}{kind}"
    return None


def _settings(lists: dict[str, str], warnings: list[str]) -> dict:
    """The nameValue.properties lists after the marker other than the cryptography ones, pipe-delimited lists
    merged across `.N` keys; unknown keys are ignored."""
    found: dict[str, list[tuple[int, str]]] = {}
    for key, value in lists.items():
        if _CRYPTO_KEY.fullmatch(key):
            continue
        base, number = _INDEXED_KEY.fullmatch(key).groups()
        name = _setting_name(base)
        if name is None:
            continue
        found.setdefault(name, []).append((int(number or 0), value))
    settings: dict = {}
    for name in SETTING_KEYS:
        values = [value for _, value in sorted(found.get(name, []), key=lambda item: item[0])]
        if not values:
            continue
        if name in _SCALAR_SETTINGS.values():
            settings[name] = values[0].strip()
        else:
            settings[name] = list(dict.fromkeys(part for value in values for part in _split(value)))
    return settings


def _split_loggers(patterns: dict, settings: dict, rule_id: str, warnings: list[str]) -> None:
    """Move the allowed loggers out of `classes`: the `valid.camel.logger` class (by simple name) and those under
    `com.guidewire.connect.`; without `valid.camel.logger` nothing is allowed."""
    valid = set(_split(settings.get("valid_camel_logger", "")))
    if not valid:
        warnings.append(f"{rule_id}: nameValue.properties has no valid.camel.logger; no logger class is allowed")
        return
    classes = patterns.get("classes", [])
    allowed = [name for name in classes if name.rsplit(".", 1)[-1] in valid or name.startswith(CONNECT_LOGGER_PREFIX)]
    patterns["classes"] = [name for name in classes if name not in allowed]
    patterns["allowed"] = allowed


def _crypto_patterns(lists: dict[str, str]) -> dict:
    found = []
    for key, value in lists.items():
        match = _CRYPTO_KEY.fullmatch(key)
        if match:
            kind = "packages" if match[1].startswith("package") else "classes"
            found.append((kind, int(match[2] or 0), value))
    patterns: dict = {}
    for kind, _, value in sorted(found, key=lambda item: (item[0], item[1])):
        for item in (part.strip() for part in value.split("|")):
            if not item:
                continue
            if kind == "packages" and not item.endswith("."):
                item += "."
            values = patterns.setdefault(kind, [])
            if item not in values:
                values.append(item)
    return patterns


def _levels(outer: zipfile.ZipFile, entries: dict, label: str, warnings: list[str]) -> dict[str, str]:
    levels: dict[str, str] = {}
    profiles = sorted(name for name, info in entries.items() if PurePosixPath(name).parent.name == "profiles" and name.endswith(".xml"))
    for name in profiles:
        try:
            root = _parse_xml(_read(outer, entries[name], label))
        except ET.ParseError as exc:
            warnings.append(f"skipped profile {name}: {exc}")
            continue
        for tool in root.iter("inspection_tool"):
            if tool.get("class") and tool.get("level"):
                levels.setdefault(tool.get("class"), tool.get("level"))
    return levels


def _jar_kind(name: str) -> tuple[str, str, str | None] | None:
    """`(language, version, studio_version)` of a plugin jar name: `insurancesuite` with the Studio version for
    `cloud-assurances-plugin-<studio version>-<version>.jar`, else the language of the name and None; None for other jars."""
    suite = _SUITE_JAR_NAME.fullmatch(name)
    if suite:
        return INSURANCESUITE, suite[2], suite[1]
    match = _JAR_NAME.fullmatch(name)
    return (match[1], match[2], None) if match else None


def parse_plugin(data: bytes, label: str) -> dict:
    """`{plugin_id, language, version, rules, reference_rules, internal_api, settings, warnings}` from the bytes of a
    plugin zip, plus `studio_version` for the InsuranceSuite plugin (language `insurancesuite`, whose rules also carry
    the `language` of their inspection); `label` names the zip in errors. Raises RulesError for a zip that is not a plugin."""
    warnings: list[str] = []
    outer = _open_zip(data, f"{label}: not a zip file")
    entries = _entries(outer, "zip", warnings)
    jars = sorted(name for name in entries if PurePosixPath(name).parent.name == "lib" and _jar_kind(PurePosixPath(name).name))
    if not jars:
        raise RulesError(f"{label}: no {JAR_PATTERN} in the zip")
    if len(jars) > 1:
        raise RulesError(f"{label}: more than one plugin jar: {', '.join(jars)}")
    jar_name = jars[0]
    language, version, studio_version = _jar_kind(PurePosixPath(jar_name).name)
    suite = language == INSURANCESUITE
    jar = _open_zip(_read(outer, entries[jar_name], label), f"{label}: {jar_name} is not a zip file")
    jar_entries = _entries(jar, "jar", warnings)
    if "META-INF/plugin.xml" not in jar_entries:
        raise RulesError(f"{label}: {jar_name} has no META-INF/plugin.xml")
    try:
        root = _parse_xml(_read(jar, jar_entries["META-INF/plugin.xml"], label), with_comments=True)
    except ET.ParseError as exc:
        raise RulesError(f"{label}: invalid META-INF/plugin.xml in {jar_name}: {exc}") from None
    levels = _levels(outer, entries, label, warnings)

    def resource(name: str | None) -> str | None:
        return _text(_read(jar, jar_entries[name], label)) if name else None

    inspections = _inspections(root)
    bundle_names = [f"{item['bundle'].replace('.', '/')}.properties" for item in inspections if item["bundle"]]
    bundle_text = resource(_find(jar_entries, *bundle_names, suffix="InspectionsBundle.properties"))
    if bundle_text is None:
        warnings.append(f"no InspectionsBundle.properties in {jar_name}; rules have no titles or messages")
    groups = _bundle_groups(read_properties(bundle_text or ""))
    name_value_text = resource(_find(jar_entries, "nameValue/nameValue.properties", suffix="nameValue.properties"))
    if name_value_text is None:
        warnings.append(f"no nameValue.properties in {jar_name}; no internal API replacements or cryptography lists")
        internal_api, lists = {}, {}
    else:
        internal_api, lists = _name_values(read_properties(name_value_text), warnings)
    settings = _settings(lists, warnings)

    rules = []
    for item in inspections:
        rule_id, short_name = item["id"], item["short_name"]
        group = groups.get(item["prefix"] or "", {})
        description_name = f"inspectionDescriptions/{short_name}.html"
        if description_name in jar_entries:
            description = html_to_text(resource(description_name))
        else:
            description = ""
            warnings.append(f"{rule_id}: no {description_name} in {jar_name}")
        check = check_of(short_name)
        patterns: dict = {}
        if check is None and not suite:
            warnings.append(f"{rule_id}: no known pattern source for {short_name}; the rule has its description only")
        for path, roles in SOURCES.get(check, []):
            simple = path.rsplit("/", 1)[1]
            class_name = _find(jar_entries, suffix=f"{path}.class")
            if class_name is None:
                warnings.append(f"{rule_id}: {simple}.class not found in {jar_name}; the rule has no patterns from it")
                continue
            try:
                strings = read_class_strings(_read(jar, jar_entries[class_name], label))
            except ValueError as exc:
                warnings.append(f"{rule_id}: cannot read {simple}.class ({exc}); the rule has no patterns from it")
                continue
            _merge_patterns(patterns, _source_patterns(strings, roles))
        if check == "cryptography":
            _merge_patterns(patterns, _crypto_patterns(lists))
        if check == "logger":
            _split_loggers(patterns, settings, rule_id, warnings)
        standard = _STANDARD.search(description)
        rules.append(
            {
                "id": rule_id,
                "short_name": short_name,
                **({"language": item["language"]} if suite else {}),
                "title": group.get("name"),
                "message": group.get("error", ""),
                "messages": {key: value for key, value in group.items() if key != "name"},
                "standard": standard[0] if standard else None,
                "level": levels.get(short_name, DEFAULT_LEVEL),
                "description": description,
                "applies_to": list(LOGGER_PRODUCTS) if check == "logger" else [],
                "check": check,
                "patterns": _ordered(patterns),
            }
        )

    inspected = {item["prefix"] for item in inspections}
    reference_rules = [
        {"id": _rule_id(f"{prefix}.name", None, prefix), "title": group.get("name"), "messages": {key: value for key, value in group.items() if key != "name"}, "checked": False}
        for prefix, group in groups.items()
        if prefix not in inspected
    ]
    return {
        "plugin_id": (root.findtext("id") or "").strip() or None,
        "language": language,
        "version": version,
        **({"studio_version": studio_version} if suite else {}),
        "rules": rules,
        "reference_rules": reference_rules,
        "internal_api": internal_api,
        "settings": settings,
        "warnings": warnings,
    }
