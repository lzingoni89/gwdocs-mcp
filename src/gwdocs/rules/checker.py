"""Check Java or Gosu source text against a Cloud Assurance ruleset, and summarise a ruleset for agents.

The check is textual: comments are removed, then imports (`import`, `import static`, Gosu `uses`),
fully qualified names and the simple names of imported classes are matched against each rule's patterns.
Nothing is compiled or type-checked, so calls through variables stay out of reach.
"""

import re
from bisect import bisect_right
from functools import lru_cache
from pathlib import Path
from typing import NamedTuple

from gwdocs.rules.plugin import RulesError

LIMITS = (
    "check_code is a text check of imports and qualified names, not the type analysis the IntelliJ Cloud Assurances plugin "
    "performs: it does not replace the plugin, but keeps generated code from starting out in violation. Reference rules are not checked."
)
# Source language -> the plugin language whose ruleset checks it: the plugin release is the ruleset, the
# source language only changes how imports are read.
RULESET_LANGUAGES = {"java": "java", "gosu": "java"}
SOURCE_LANGUAGES = tuple(RULESET_LANGUAGES)
EXTENSIONS = {".java": "java", ".gs": "gosu", ".gsx": "gosu", ".gst": "gosu"}
INTERNAL_PREFIXES = ("com.guidewire.", "gw.internal.")
TEST_PATH = "/src/test/"
CHECKS = ("jdbc", "file_system", "keystore", "multithreading", "logger", "cryptography", "internal_api")
DEFAULT_WORDING = {
    "fix.with": "use {1} instead",
    "remove": "must be removed",
    "no.fix": "no replacement yet",
    "notexist": "internal package without a known replacement",
}
MAX_RELATED = 20
MISSING_RULESET = "no Cloud Assurance ruleset imported; run `gwdocs rules import <zip>` with the Cloud Assurances plugin zip"
MISSING_GOSU_RULESET = (
    "no Cloud Assurance or Guidewire Studio ruleset imported; run `gwdocs rules import <zip>` with the Cloud Assurances plugin zip "
    "or `gwdocs rules import <application directory>` with an InsuranceSuite application directory"
)

_IDENT = r"[A-Za-z_$][\w$]*"
_NAME = rf"{_IDENT}(?:\.{_IDENT})*(?:\.\*)?"
_IMPORTS = {
    "java": re.compile(rf"^[ \t]*import[ \t]+(?P<static>static[ \t]+)?(?P<name>{_NAME})[ \t]*;", re.M),
    "gosu": re.compile(rf"^[ \t]*uses[ \t]+(?P<name>{_NAME})[ \t]*;?", re.M),
}
_PACKAGE = re.compile(rf"^[ \t]*package[ \t]+{_NAME}[ \t]*;?", re.M)
_CHAIN = re.compile(rf"(?<![\w$.]){_IDENT}(?:\.{_IDENT})*")
_CALL_AFTER = re.compile(r"\s*\(")
_CALL_MARKER = re.compile(rf"({_IDENT})\(\)")
_IF = re.compile(r"(?<![\w$])if\s*\(")
_NEGATION = re.compile(r"!|\|\||(?<![\w$])(?:not|or)(?![\w$])")


class _Ref(NamedTuple):
    start: int
    end: int
    resolved: str
    literal: str
    kind: str


def language_of(path) -> str | None:
    """The source language of a file from its extension (`.java`, `.gs`, `.gsx`, `.gst`), or None."""
    return EXTENSIONS.get(Path(path).suffix.lower())


def ruleset_language(language: str) -> str:
    """The plugin language whose ruleset checks `language` source; RulesError for an unknown language."""
    if language not in RULESET_LANGUAGES:
        raise RulesError(f"unknown language {language!r}; expected java or gosu")
    return RULESET_LANGUAGES[language]


def _class_part(name: str) -> str:
    """`a.b.C.member` -> `a.b.C`: the components up to the first capitalised one (the whole name without one)."""
    parts = name.split(".")
    for index, part in enumerate(parts):
        if part[:1].isupper():
            return ".".join(parts[: index + 1])
    return name


def _prefixes(name: str) -> list[str]:
    parts = name.split(".")
    return [".".join(parts[:end]) for end in range(len(parts), 0, -1)]


def _first_prefix(name: str, names) -> str | None:
    return next((prefix for prefix in _prefixes(name) if prefix in names), None) if names else None


def _hit(name: str, target: str) -> bool:
    return name == target or name.startswith(target + ".")


@lru_cache(maxsize=256)
def _regex(pattern: str) -> re.Pattern | None:
    try:
        return re.compile(pattern)
    except re.error:
        return None


def _product_key(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.casefold())


def _blank(buffers, start: int, end: int) -> None:
    for buffer in buffers:
        for index in range(start, end):
            if buffer[index] != "\n":
                buffer[index] = " "


def _mask(text: str) -> tuple[str, str]:
    """`text` with comments blanked, and the same with string and character literal contents blanked too.

    Both keep every offset and line break of `text`, so positions map back to the original lines.
    """
    code, bare = list(text), list(text)
    i, n = 0, len(text)
    while i < n:
        if text.startswith("//", i):
            end = text.find("\n", i)
            end = n if end < 0 else end
            _blank((code, bare), i, end)
        elif text.startswith("/*", i):
            end = text.find("*/", i + 2)
            end = n if end < 0 else end + 2
            _blank((code, bare), i, end)
        elif text.startswith('"""', i):
            close = text.find('"""', i + 3)
            end = n if close < 0 else close + 3
            _blank((bare,), i + 3, n if close < 0 else close)
        elif text[i] in "\"'":
            quote, j = text[i], i + 1
            while j < n and text[j] not in (quote, "\n"):
                j += 2 if text[j] == "\\" else 1
            j = min(j, n)
            _blank((bare,), i + 1, j)
            end = j + 1 if j < n and text[j] == quote else j
        else:
            i += 1
            continue
        i = max(end, i + 1)
    return "".join(code), "".join(bare)


def _closing(text: str, start: int, opening: str, closing: str) -> int | None:
    depth = 0
    for index in range(start, len(text)):
        if text[index] == opening:
            depth += 1
        elif text[index] == closing:
            depth -= 1
            if depth == 0:
                return index
    return None


class _Source:
    """One source text: its masked views, line starts and resolved references."""

    def __init__(self, text: str, language: str, known: set[str], java_lang: set[str]):
        self.code, bare = _mask(text)
        self.starts = [0, *(match.end() for match in re.finditer("\n", text))]
        body = list(bare)
        for match in _PACKAGE.finditer(bare):
            _blank((body,), match.start(), match.end())
        imports = []
        for match in _IMPORTS[language].finditer(bare):
            imports.append((match.start("name"), match.group("name")))
            _blank((body,), match.start(), match.end())
        self.body = "".join(body)

        simple: dict[str, str] = {}
        for _, name in imports:
            if not name.endswith(".*"):
                simple.setdefault(name.rpartition(".")[2], name)
        for _, name in imports:
            if name.endswith(".*"):
                for cls in sorted(known):
                    package, _, short = cls.rpartition(".")
                    if package == name[:-2]:
                        simple.setdefault(short, cls)
        for cls in sorted(java_lang):
            simple.setdefault(cls.rpartition(".")[2], cls)

        self.refs = [_Ref(start, start + len(name), name, name, "import") for start, name in imports]
        for match in _CHAIN.finditer(self.body):
            chain = match.group()
            first, dot, rest = chain.partition(".")
            if first in simple:
                resolved = simple[first] + dot + rest
            elif dot:
                resolved = chain
            else:
                continue
            self.refs.append(_Ref(match.start(), match.end(), resolved, chain, "code"))

    def line(self, position: int) -> int:
        return bisect_right(self.starts, position)


def rule_active(rule: dict, internal_api: dict) -> bool:
    """Whether the checker runs `rule`: a known check with patterns (the internal-API map for `internal_api`)."""
    check = rule.get("check")
    if check == "internal_api":
        return bool(internal_api)
    patterns = rule.get("patterns") or {}
    return check in CHECKS and any(patterns.get(kind) for kind in ("classes", "packages", "markers"))


def _applies(rule: dict, product: str | None) -> bool:
    products = rule.get("applies_to") or []
    return not product or not products or _product_key(product) in {_product_key(name) for name in products}


def _message(rule: dict) -> str:
    return rule.get("message") or rule.get("title") or rule["id"]


def _finding(rule: dict, line: int, match: str, message: str, level: str | None = None, replacement: str | None = None) -> dict:
    finding = {
        "rule_id": rule["id"],
        "standard": rule.get("standard"),
        "level": level or rule.get("level") or "WARNING",
        "line": line,
        "match": match,
        "message": message.replace("{0}", match),
    }
    if replacement:
        finding["replacement"] = replacement
    return finding


def _class_match(resolved: str, classes: set[str], packages: list[str]) -> str | None:
    match = _first_prefix(resolved, classes)
    if match:
        return match
    return _class_part(resolved) if any(resolved.startswith(package) for package in packages) else None


def _references(rule: dict, source: _Source) -> list[dict]:
    patterns = rule["patterns"]
    classes, packages, allowed = set(patterns.get("classes", [])), patterns.get("packages", []), set(patterns.get("allowed", []))
    found = []
    for ref in source.refs:
        if _first_prefix(ref.resolved, allowed):
            continue
        match = _class_match(ref.resolved, classes, packages)
        if match:
            found.append(_finding(rule, source.line(ref.start), match, _message(rule)))
    return found


def _markers(rule: dict, source: _Source) -> list[dict]:
    found = []
    for marker in rule["patterns"].get("markers", []):
        call = _CALL_MARKER.fullmatch(marker)
        if call:
            pattern, text = rf"\.\s*{re.escape(call.group(1))}\s*\(\s*\)", source.body
        else:
            pattern = (r"(?<![\w$])" if re.match(r"[\w$]", marker) else "") + re.escape(marker)
            text = source.code if any(quote in marker for quote in "\"'") else source.body
        for match in re.finditer(pattern, text):
            found.append(_finding(rule, source.line(match.start()), re.sub(r"\s+", "", match.group()), _message(rule)))
    return found


def _guarded(body: str, guard_regexes: list[str]) -> list[tuple[int, int]]:
    """Spans of the blocks of `if`s whose condition matches a guard regex and is neither negated nor an alternative."""
    guards = [regex for regex in map(_regex, guard_regexes) if regex]
    spans = []
    for match in _IF.finditer(body) if guards else ():
        close = _closing(body, match.end() - 1, "(", ")")
        if close is None:
            continue
        condition = body[match.end() : close]
        if _NEGATION.search(condition) or not any(regex.search(condition) for regex in guards):
            continue
        start = close + 1
        while start < len(body) and body[start].isspace():
            start += 1
        if body.startswith("{", start):
            end = _closing(body, start, "{", "}")
        else:
            ends = [position for position in (body.find(";", start), body.find("\n", start)) if position >= 0]
            end = min(ends) if ends else None
        spans.append((start, len(body) if end is None else end + 1))
    return spans


def _file_system(rule: dict, source: _Source, path: str | None) -> list[dict]:
    if path and TEST_PATH in str(path).replace("\\", "/"):
        return []
    patterns = rule["patterns"]
    classes, packages = set(patterns.get("classes", [])), patterns.get("packages", [])
    method_regex = patterns.get("method_regex", {})
    guarded = _guarded(source.body, patterns.get("guard_regexes", []))
    found = []
    for ref in source.refs:
        if ref.kind != "code" or any(start <= ref.start < end for start, end in guarded):
            continue
        match = _class_match(ref.resolved, classes, packages)
        if not match:
            continue
        if match not in method_regex:
            found.append(_finding(rule, source.line(ref.start), match, _message(rule)))
            continue
        method = ref.resolved[len(match) + 1 :]
        regex = _regex(method_regex[match])
        if method and "." not in method and regex and regex.fullmatch(method) and _CALL_AFTER.match(source.body, ref.end):
            found.append(_finding(rule, source.line(ref.start), f"{match}.{method}", _message(rule)))
    return found


def _wording(rule: dict, case: str, replacement: str | None = None) -> str:
    """Plugin wording of an internal-API case: `{1}` is the replacement, `{0}` (the element) is filled by `_finding`."""
    return ((rule.get("messages") or {}).get(case) or DEFAULT_WORDING[case]).replace("{1}", replacement or "")


def _internal_finding(rule: dict, line: int, key: str, entry: dict) -> dict:
    replacement = entry.get("replacement")
    case = "fix.with" if replacement else "remove" if entry.get("remove") else "no.fix"
    return _finding(rule, line, key, _wording(rule, case, replacement), entry.get("level") or "WARNING", replacement)


def _internal_api(rule: dict, entries: dict, source: _Source, allowed: set[str]) -> list[dict]:
    methods: dict[str, list[tuple[str, str]]] = {}
    members, known = set(), set(allowed)
    for key in entries:
        if key.endswith("()"):
            cls, _, method = key[:-2].rpartition(".")
            methods.setdefault(cls, []).append((method, key))
            known.add(cls)
            continue
        parent = key.rpartition(".")[0]
        if parent.rpartition(".")[2][:1].isupper():
            members.add(key)
            known.add(parent)
        known.add(key)
    found = []
    for ref in source.refs:
        line = source.line(ref.start)
        key = next((prefix for prefix in _prefixes(ref.resolved) if prefix in entries and (prefix not in members or _hit(ref.literal, prefix))), None)
        if key:
            found.append(_internal_finding(rule, line, key, entries[key]))
        elif ref.resolved.startswith(INTERNAL_PREFIXES) and not _first_prefix(ref.resolved, known):
            match = _class_part(ref.resolved)
            found.append(_finding(rule, line, match, _wording(rule, "notexist"), "WARNING"))
    for cls, calls in methods.items():
        if not any(_hit(ref.resolved, cls) for ref in source.refs):
            continue
        for method, key in calls:
            for match in re.finditer(rf"\.\s*{re.escape(method)}\s*\(", source.body):
                found.append(_internal_finding(rule, source.line(match.start()), key, entries[key]))
    return found


def check_code(ruleset: dict, code: str, language: str, product: str | None = None, path: str | None = None) -> dict:
    """Findings of `code` (`java` or `gosu` source) against `ruleset`.

    `product` (e.g. `IntegrationGateway`) skips rules that apply to other products; `path` skips the
    file-system rule under `/src/test/`. Returns `{"ruleset_version", "findings", "limits"}`; findings are
    ordered by line and carry `rule_id`, `standard`, `level`, `line`, `match`, `message` and, when there
    is one, `replacement`.
    """
    ruleset_language(language)
    rules = ruleset.get("rules", [])
    entries = ruleset.get("internal_api") or {}
    rule_classes = {cls for rule in rules for cls in (rule.get("patterns") or {}).get("classes", [])}
    allowed = {cls for rule in rules if rule.get("check") == "logger" for cls in (rule.get("patterns") or {}).get("allowed", [])}
    known = rule_classes | {_class_part(key.removesuffix("()")) for key in entries}
    java_lang = {cls for cls in rule_classes if cls.startswith("java.lang.") and cls.count(".") == 2}
    source = _Source(code.replace("\r\n", "\n"), language, known, java_lang)
    findings: dict[tuple, dict] = {}
    for rule in rules:
        if not rule_active(rule, entries) or not _applies(rule, product):
            continue
        if rule["check"] == "internal_api":
            found = _internal_api(rule, entries, source, allowed)
        elif rule["check"] == "file_system":
            found = _file_system(rule, source, path)
        else:
            found = _references(rule, source) + _markers(rule, source)
        for finding in found:
            findings.setdefault((finding["rule_id"], finding["line"], finding["match"], finding["message"]), finding)
    ordered = sorted(findings.values(), key=lambda finding: (finding["line"], finding["rule_id"], finding["match"]))
    return {"ruleset_version": ruleset.get("version"), "findings": ordered, "limits": LIMITS}


def rules_summary(ruleset: dict) -> dict:
    """The ruleset for an agent: each rule with its pattern counts, reference rules as id and title, and
    the size (not the content) of the internal-API map."""
    entries = ruleset.get("internal_api") or {}
    rules = []
    for rule in ruleset.get("rules", []):
        if rule.get("check") == "internal_api":
            counts = {"internal_api": len(entries)} if entries else {}
        else:
            counts = {kind: len(value) for kind, value in (rule.get("patterns") or {}).items() if value}
        rules.append(
            {
                "id": rule["id"],
                "title": rule.get("title"),
                "standard": rule.get("standard"),
                "level": rule.get("level"),
                "description": rule.get("description"),
                "applies_to": rule.get("applies_to") or [],
                "checked": rule_active(rule, entries),
                "patterns": counts,
            }
        )
    return {
        "language": ruleset.get("language"),
        "version": ruleset.get("version"),
        "imported_at": ruleset.get("imported_at"),
        "rules": rules,
        "reference_rules": [{"id": rule["id"], "title": rule.get("title")} for rule in ruleset.get("reference_rules", [])],
        "internal_api_entries": len(entries),
        "limits": LIMITS,
    }


def lookup_internal_api(ruleset: dict, symbol: str, limit: int = MAX_RELATED) -> dict:
    """The internal-API entry of `symbol` (an exact key), else the keys of its class or starting with it (at most `limit`)."""
    entries = ruleset.get("internal_api") or {}
    symbol = symbol.strip()
    if symbol in entries:
        return {"ruleset_version": ruleset.get("version"), "symbol": symbol, "match": {"key": symbol, **entries[symbol]}, "related": [], "truncated": False}
    cls = _class_part(symbol.removesuffix("()"))
    related = sorted(key for key in entries if _hit(key, cls) or key.startswith(symbol))
    return {
        "ruleset_version": ruleset.get("version"),
        "symbol": symbol,
        "match": None,
        "related": [{"key": key, **entries[key]} for key in related[:limit]],
        "truncated": len(related) > limit,
    }
