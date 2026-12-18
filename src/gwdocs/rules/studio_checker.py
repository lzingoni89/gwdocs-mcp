"""Check Gosu source text against the Guidewire Studio inspections, and merge those findings with the Cloud Assurance ones;
look up the Gosu compiler messages of the Studio ruleset.

Ten inspections are reimplemented as text patterns over the source with comments and string contents blanked.
Each takes its class and method names from the `patterns` the importer read from the inspection's class files;
`runWithNewBundle` is the one name held here. Three style inspections (redundant semicolon, line length, private
variable name) need no names. There is no type information, so false positives and misses are possible.
"""

import re
from bisect import bisect_right
from functools import cache

from gwdocs.rules.checker import (
    MISSING_GOSU_RULESET,
    MISSING_RULESET,
    check_code,
    ruleset_language,
)
from gwdocs.rules.plugin import RulesError
from gwdocs.rules.source import closing_index, make_finding, mask

STUDIO_LIMITS = (
    "The Guidewire Studio inspections are text checks without type information, not the inspections Guidewire Studio "
    "runs: false positives and misses are possible, and only the inspections listed as checked are checked."
)
STUDIO_SOURCE_LANGUAGES = ("gosu",)
STUDIO_STYLE_CHECKS = ("redundant_semicolon", "line_length", "private_var_name")
STUDIO_CHECKS = (
    "new_date",
    "where_then_filter",
    "where_count",
    "select_then_filter",
    "query_intersect",
    "new_entity_bundle",
    "explicit_commit",
    "big_number",
    "big_number_value_of",
    "driver_manager",
    *STUDIO_STYLE_CHECKS,
)
# The right margin the Line is too long inspection reports (`121/120`); the plugin holds it in no string constant.
LINE_LIMIT = 120
OPEN_ACCESS = {"public", "protected", "internal"}
MODIFIERS = OPEN_ACCESS | {"private", "static", "final", "transient", "override", "abstract"}
NEW_BUNDLE_BLOCK = "runWithNewBundle"
SELECT = "select"
SELECT_FILTERS = {"where", "firstwhere", "singlewhere", "wheretypeis"}
WHERE_STARTS = {"where", "wheretypeis"}
# The plugin does not report a chain that starts at whereTypeIs (seen comparing with a real Studio inspection run).
FILTER_STARTS = {"where"}
COUNTERS = {"count", "size", "length"}
BIG_NUMBERS = {"BigDecimal", "BigInteger"}

_IDENT = r"[A-Za-z_$][\w$]*"
_MEMBER_CALL = re.compile(rf"\.\s*(?P<name>{_IDENT})\s*\(")
_NEXT_MEMBER = re.compile(rf"\s*(?P<dot>\.)\s*(?P<name>{_IDENT})(?P<call>\s*\()?")
_COMPARED = re.compile(r"\s*(?:==|!=|>=|<=|>|<)\s*[01](?![\w.$])")
_EMPTY_CALL = re.compile(r"\s*\)")
_BLOCK = re.compile(rf"(?<![\w$]){NEW_BUNDLE_BLOCK}\s*\(", re.IGNORECASE)
_NUMBER = re.compile(r"[+-]?\s*(?:0[xX][0-9a-fA-F_]+|(?:\d[\d_]*(?:\.\d[\d_]*)?|\.\d[\d_]*)(?:[eE][+-]?\d+)?)[A-Za-z]*")
_STRING = re.compile(r"\"(?:[^\"\\\n]|\\.)*\"|'(?:[^'\\\n]|\\.)*'")
_LINE_END_SEMICOLON = re.compile(r";[ \t]*$", re.MULTILINE)
# The plugin leaves the `;` of the last `uses` line and of an `if` whose body has no braces (seen in a real Studio run).
_SEMICOLON_KEPT = re.compile(r"[ \t]*(?:else\s+)?if\s*\([^{\n]*$")
_USES_LINE = re.compile(r"^[ \t]*uses\s", re.MULTILINE)
_VAR = re.compile(rf"(?<![\w$.])var\s+(?P<name>{_IDENT})")
_TYPE_HEADER = re.compile(r"(?<![\w$.])(?:class|interface|enhancement|structure|enum)\s+[A-Za-z_$]")
_NEW_TYPE = re.compile(r"(?<![\w$.])new\s+[\w$.]+\s*(?:<[^(){};]*>)?\s*$")
_MODIFIER_RUN = re.compile(rf"(?:(?<![\w$.])(?:{'|'.join(sorted(MODIFIERS))})\s+)*$")
_HEADER_REACH = 400

GOSU_ERROR_LIMIT = 10
CONTAINED_TEMPLATE_MIN = 12
SHARED_WORDS_MIN = 2
_PLACEHOLDER = re.compile(r"\{\s*\d+\s*(?:,[^{}]*)?\}")
_WORD = re.compile(r"[^\W\d_]{3,}")


class _Text:
    """One Gosu source: its text with comments blanked (`code`), also with string contents blanked (`bare`), and line starts."""

    def __init__(self, text: str):
        self.text = text
        self.code, self.bare = mask(text)
        self.starts = [0, *(match.end() for match in re.finditer("\n", text))]

    def line(self, position: int) -> int:
        return bisect_right(self.starts, position)

    def call(self, prefix: str, opening: int) -> str:
        """`prefix(` for a call with arguments, `prefix()` for one without."""
        return f"{prefix}()" if _EMPTY_CALL.match(self.bare, opening + 1) else f"{prefix}("

    def argument(self, opening: int) -> str | None:
        """The text of the argument list opened at `opening`, comments blanked and strings kept; None when unclosed."""
        close = closing_index(self.bare, opening, "(", ")")
        return None if close is None else self.code[opening + 1 : close].strip()


def _patterns(rule: dict) -> dict:
    return rule.get("patterns") or {}


def _classes(rule: dict, simple: set[str] | None = None) -> list[str]:
    names = _patterns(rule).get("classes") or []
    return [name for name in names if simple is None or name.rpartition(".")[2] in simple]


def _methods(rule: dict) -> set[str]:
    return {name.casefold() for name in _patterns(rule).get("methods") or []}


def _class_regex(names: list[str]) -> str:
    """A listed class written by its simple or its qualified name, as the group `cls`."""
    spellings = sorted({spelling for name in names for spelling in (name, name.rpartition(".")[2])}, key=len, reverse=True)
    return rf"(?<![\w$.])(?P<cls>{'|'.join(map(re.escape, spellings))})(?![\w$])"


def _simple(name: str) -> str:
    return name.rpartition(".")[2]


def _new_date_classes(rule: dict) -> list[str]:
    return _classes(rule, {"Date"})


def _big_classes(rule: dict) -> list[str]:
    return _classes(rule, BIG_NUMBERS)


NEEDS = {
    "new_date": lambda rule: bool(_new_date_classes(rule)),
    "where_then_filter": lambda rule: bool(_methods(rule) & FILTER_STARTS),
    "where_count": lambda rule: bool(_methods(rule) & WHERE_STARTS and _methods(rule) & COUNTERS),
    "select_then_filter": lambda rule: bool(_methods(rule) & SELECT_FILTERS),
    "query_intersect": lambda rule: "intersect" in _methods(rule) and any("." in name for name in _classes(rule)),
    "new_entity_bundle": lambda rule: bool(_classes(rule)),
    "explicit_commit": lambda rule: "commit" in _methods(rule),
    "big_number": lambda rule: bool(_big_classes(rule)),
    "big_number_value_of": lambda rule: bool(_big_classes(rule)) and "valueof" in _methods(rule),
    "driver_manager": lambda rule: bool(_classes(rule)) and "getconnection" in _methods(rule),
    "redundant_semicolon": lambda rule: True,
    "line_length": lambda rule: True,
    "private_var_name": lambda rule: True,
}


def studio_rule_checked(rule: dict) -> bool:
    """Whether `rule` has one of the text checks and its `patterns` hold the names that check needs."""
    needs = NEEDS.get(rule.get("check"))
    return bool(needs and needs(rule))


def _member_text(text: _Text, follow: re.Match) -> str:
    name = follow.group("name")
    return text.call(f".{name}", follow.end("call") - 1) if follow.group("call") else f".{name}"


def _new_calls(text: _Text, names: list[str]):
    for match in re.finditer(rf"(?<![\w$.])new\s+{_class_regex(names)}\s*\(", text.bare):
        yield match, match.end() - 1


def _new_date(rule: dict, text: _Text):
    for match, opening in _new_calls(text, _new_date_classes(rule)):
        if _EMPTY_CALL.match(text.bare, opening + 1):
            yield match.start(), f"new {match.group('cls')}()", _simple(match.group("cls"))


def _new_entity_bundle(rule: dict, text: _Text):
    for match, opening in _new_calls(text, _classes(rule)):
        yield match.start(), text.call(f"new {match.group('cls')}", opening), _simple(match.group("cls"))


def _literal(argument: str | None, strings: bool) -> bool:
    if not argument:
        return False
    return bool(_NUMBER.fullmatch(argument) or (strings and _STRING.fullmatch(argument)))


def _big_number(rule: dict, text: _Text):
    for match, opening in _new_calls(text, _big_classes(rule)):
        if _literal(text.argument(opening), strings=True):
            yield match.start(), f"new {match.group('cls')}(", _simple(match.group("cls"))


def _static_calls(text: _Text, names: list[str], method: str):
    for match in re.finditer(rf"{_class_regex(names)}\s*\.\s*(?P<method>{_IDENT})\s*\(", text.bare):
        if match.group("method").casefold() == method:
            yield match, match.end() - 1


def _big_number_value_of(rule: dict, text: _Text):
    for match, opening in _static_calls(text, _big_classes(rule), "valueof"):
        if _literal(text.argument(opening), strings=False):
            yield match.start(), f"{match.group('cls')}.{match.group('method')}(", match.group("method")


def _driver_manager(rule: dict, text: _Text):
    for match, opening in _static_calls(text, _classes(rule), "getconnection"):
        yield match.start(), text.call(f"{match.group('cls')}.{match.group('method')}", opening), match.group("method")


def _chained(text: _Text, starts: set[str]):
    """Each call `.start(...)` of `starts` and the member that directly follows its closing parenthesis."""
    for match in _MEMBER_CALL.finditer(text.bare):
        if match.group("name").casefold() not in starts:
            continue
        close = closing_index(text.bare, match.end() - 1, "(", ")")
        follow = None if close is None else _NEXT_MEMBER.match(text.bare, close + 1)
        if follow:
            yield follow


def _filter_after(text: _Text, starts: set[str], filters: set[str]):
    for follow in _chained(text, starts):
        if follow.group("name").casefold() in filters:
            yield follow.start("dot"), _member_text(text, follow), follow.group("name")


def _where_then_filter(rule: dict, text: _Text):
    yield from _filter_after(text, _methods(rule) & FILTER_STARTS, _methods(rule))


def _select_then_filter(rule: dict, text: _Text):
    yield from _filter_after(text, {SELECT}, _methods(rule) & SELECT_FILTERS)


def _where_count(rule: dict, text: _Text):
    counters = _methods(rule) & COUNTERS
    for follow in _chained(text, _methods(rule) & WHERE_STARTS):
        if follow.group("name").casefold() not in counters:
            continue
        end = follow.end()
        if follow.group("call"):
            empty = _EMPTY_CALL.match(text.bare, end)
            if not empty:
                continue
            end = empty.end()
        if _COMPARED.match(text.bare, end):
            yield follow.start("dot"), _member_text(text, follow), follow.group("name")


def _query_intersect(rule: dict, text: _Text):
    packages = {name.rpartition(".")[0] + "." for name in _classes(rule) if "." in name}
    if not any(re.search(rf"(?<![\w$.]){re.escape(package)}", text.bare) for package in packages):
        return
    for match in _MEMBER_CALL.finditer(text.bare):
        if match.group("name").casefold() == "intersect":
            yield match.start(), text.call(f".{match.group('name')}", match.end() - 1), match.group("name")


def _explicit_commit(rule: dict, text: _Text):
    for block in _BLOCK.finditer(text.bare):
        close = closing_index(text.bare, block.end() - 1, "(", ")")
        end = len(text.bare) if close is None else close
        for match in _MEMBER_CALL.finditer(text.bare, block.end(), end):
            if match.group("name").casefold() == "commit" and _EMPTY_CALL.match(text.bare, match.end()):
                yield match.start(), f".{match.group('name')}()", match.group("name")


def _redundant_semicolon(rule: dict, text: _Text):
    uses = [text.line(match.start()) for match in _USES_LINE.finditer(text.bare)]
    for match in _LINE_END_SEMICOLON.finditer(text.bare):
        line = text.line(match.start())
        if (uses and line == uses[-1]) or _SEMICOLON_KEPT.match(text.bare, text.starts[line - 1], match.start()):
            continue
        yield match.start(), ";", ";"


def _line_length(rule: dict, text: _Text):
    for start, line in zip(text.starts, text.text.split("\n")):
        length = len(line.rstrip())
        if length > LINE_LIMIT:
            yield start, f"{length}/{LINE_LIMIT}", f"{length}/{LINE_LIMIT}"


def _type_body(bare: str, opening: int) -> bool:
    """Whether the `{` at `opening` opens a class body: a type declaration or an anonymous class `new T(...) {`."""
    reach = max(bare.rfind("{", 0, opening), bare.rfind("}", 0, opening), bare.rfind(";", 0, opening), opening - _HEADER_REACH)
    header = bare[reach + 1 : opening].rstrip()
    if _TYPE_HEADER.search(header):
        return True
    if not header.endswith(")"):
        return False
    depth, index = 0, len(header) - 1
    while index >= 0:
        depth += {")": 1, "(": -1}.get(header[index], 0)
        if depth == 0:
            return bool(_NEW_TYPE.search(header, 0, index))
        index -= 1
    return False


def _fields(text: _Text):
    """Each `var` declared directly in a class body, with the modifiers written before it."""
    bodies: list[bool] = []
    events = sorted(
        [(match.start(), match) for match in _VAR.finditer(text.bare)] + [(index, char) for index, char in enumerate(text.bare) if char in "{}"], key=lambda event: event[0]
    )
    for position, event in events:
        if event == "{":
            bodies.append(_type_body(text.bare, position))
        elif event == "}":
            if bodies:
                bodies.pop()
        elif bodies and bodies[-1]:
            run = _MODIFIER_RUN.search(text.bare, max(0, position - _HEADER_REACH), position)
            yield event, set(run.group().split()) if run else set()


def _private_var_name(rule: dict, text: _Text):
    for match, modifiers in _fields(text):
        name = match.group("name")
        if not modifiers & OPEN_ACCESS and not name.startswith("_"):
            yield match.start("name"), name, name


CHECKS = {
    "new_date": _new_date,
    "where_then_filter": _where_then_filter,
    "where_count": _where_count,
    "select_then_filter": _select_then_filter,
    "query_intersect": _query_intersect,
    "new_entity_bundle": _new_entity_bundle,
    "explicit_commit": _explicit_commit,
    "big_number": _big_number,
    "big_number_value_of": _big_number_value_of,
    "driver_manager": _driver_manager,
    "redundant_semicolon": _redundant_semicolon,
    "line_length": _line_length,
    "private_var_name": _private_var_name,
}


def _message(rule: dict, member: str) -> str:
    text = rule.get("message") or rule.get("title") or rule["id"]
    return text.replace(" #loc", "").replace("#loc", "").replace("#ref", member).replace("{0}", member)


def _ordered(findings) -> list[dict]:
    unique: dict[tuple, dict] = {}
    for finding in findings:
        unique.setdefault((finding["rule_id"], finding["line"], finding["match"], finding["message"]), finding)
    return sorted(unique.values(), key=lambda finding: (finding["line"], finding["rule_id"], finding["match"]))


def studio_findings(ruleset: dict, code: str, *, style: bool = True) -> list[dict]:
    """Findings of Gosu `code` against the checked rules of the Studio `ruleset`, ordered by line then rule id.

    Each is `{rule_id, standard, level, line, match, message}`: `match` is the matched call text and the
    message has `#ref` and `{0}` replaced by the matched member name and ` #loc` removed. With `style=False`
    the style checks (`STUDIO_STYLE_CHECKS`) do not run.
    """
    text = _Text(code.replace("\r\n", "\n"))
    found = []
    for rule in ruleset.get("rules", []):
        if not studio_rule_checked(rule) or (not style and rule["check"] in STUDIO_STYLE_CHECKS):
            continue
        for position, match, member in CHECKS[rule["check"]](rule, text):
            found.append(make_finding(rule, text.line(position), match, _message(rule, member)))
    return _ordered(found)


def studio_summary(ruleset: dict) -> dict:
    """The Studio ruleset for an agent: each inspection with whether `check_code` checks it, and `style: true`
    on the inspections whose check is a style check."""
    rules = [
        {
            "id": rule["id"],
            "title": rule.get("title"),
            "group": rule.get("group"),
            "language": rule.get("language"),
            "level": rule.get("level"),
            "enabled_by_default": rule.get("enabled_by_default"),
            "description": rule.get("description"),
            "checked": studio_rule_checked(rule),
            **({"style": True} if rule.get("check") in STUDIO_STYLE_CHECKS else {}),
        }
        for rule in ruleset.get("rules", [])
    ]
    return {"version": ruleset.get("version"), "imported_at": ruleset.get("imported_at"), "rules": rules}


@cache
def _template_regex(template: str) -> re.Pattern:
    """The template with each `{n}` (or `{n,format}`) standing for any text on a line and `''` read as `'`; compiled
    once per template, since a catalog holds more templates than the `re` module caches."""
    parts = _PLACEHOLDER.split(template.strip())
    return re.compile(".*?".join(re.escape(part.replace("''", "'")) for part in parts), re.IGNORECASE)


def _template_matches(template: str, text: str) -> bool:
    pattern = _template_regex(template)
    return bool(pattern.fullmatch(text) or (len(template) >= CONTAINED_TEMPLATE_MIN and pattern.search(text)))


def _words(text: str) -> set[str]:
    return {word.casefold() for word in _WORD.findall(_PLACEHOLDER.sub(" ", text))}


def _shared_words(catalog: dict[str, str], text: str) -> list[str]:
    """Keys of the templates sharing at least two words with `text`, most shared first, then fewest template words."""
    wanted = _words(text)
    scored = []
    for key, message in catalog.items():
        own = _words(message)
        shared = len(wanted & own)
        if shared >= SHARED_WORDS_MIN:
            scored.append((-shared, len(own), key))
    return [key for *_, key in sorted(scored)]


def lookup_gosu_error(ruleset: dict, text: str, limit: int = GOSU_ERROR_LIMIT) -> dict:
    """The Gosu compiler messages of the Studio `ruleset` for a key or a printed compiler message.

    Returns `{version, text, matches: [{key, message}], truncated}`: the exact key, then the templates matching the whole
    `text` with each `{n}` standing for any text (or contained in it, for templates of 12 characters or more), longest
    first; only when none matched, the templates sharing the most words of 3+ letters (at least two) with `text`.
    """
    catalog = ruleset.get("gosu_errors") or {}
    wanted = text.strip()
    found = [wanted] if wanted in catalog else []
    if wanted:
        templates = [key for key, message in catalog.items() if key not in found and _template_matches(message, wanted)]
        found += sorted(templates, key=lambda key: (-len(catalog[key]), key))
        if not found:
            found = _shared_words(catalog, wanted)
    limit = max(1, int(limit))
    return {
        "version": ruleset.get("version"),
        "text": text,
        "matches": [{"key": key, "message": catalog[key]} for key in found[:limit]],
        "truncated": len(found) > limit,
    }


def check_all(ruleset: dict | None, studio: dict | None, code: str, language: str, product: str | None = None, path: str | None = None, *, style: bool = True) -> dict:
    """Findings of `code` against the Cloud Assurance `ruleset` and, for Gosu, the Studio inspections of `studio`.

    Java needs `ruleset` and never runs the Studio checks; Gosu needs either. Returns `{"ruleset_version",
    "findings", "limits"}` plus `"studio_version"` when the Studio checks ran; findings of both are ordered by
    line then rule id. `style=False` leaves out the Studio style checks only. RulesError for an unknown language
    or a missing ruleset.
    """
    ruleset_language(language)
    if language not in STUDIO_SOURCE_LANGUAGES or studio is None:
        if ruleset is None:
            raise RulesError(MISSING_GOSU_RULESET if language in STUDIO_SOURCE_LANGUAGES else MISSING_RULESET)
        return check_code(ruleset, code, language, product=product, path=path)
    assurance = check_code(ruleset, code, language, product=product, path=path) if ruleset else None
    findings = (assurance["findings"] if assurance else []) + studio_findings(studio, code, style=style)
    return {
        "ruleset_version": assurance["ruleset_version"] if assurance else None,
        "studio_version": studio.get("version"),
        "findings": _ordered(findings),
        "limits": " ".join(part for part in (assurance and assurance["limits"], STUDIO_LIMITS) if part),
    }
