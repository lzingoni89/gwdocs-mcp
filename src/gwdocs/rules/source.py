"""Source text helpers shared by the Cloud Assurance and the Guidewire Studio checkers: blanking comments and
literals while keeping offsets, finding a closing bracket, and building a finding.
"""


def blank(buffers, start: int, end: int) -> None:
    for buffer in buffers:
        for index in range(start, end):
            if buffer[index] != "\n":
                buffer[index] = " "


def mask(text: str) -> tuple[str, str]:
    """`text` with comments blanked, and the same with string and character literal contents blanked too.

    Both keep every offset and line break of `text`, so positions map back to the original lines.
    """
    code, bare = list(text), list(text)
    i, n = 0, len(text)
    while i < n:
        if text.startswith("//", i):
            end = text.find("\n", i)
            end = n if end < 0 else end
            blank((code, bare), i, end)
        elif text.startswith("/*", i):
            end = text.find("*/", i + 2)
            end = n if end < 0 else end + 2
            blank((code, bare), i, end)
        elif text.startswith('"""', i):
            close = text.find('"""', i + 3)
            end = n if close < 0 else close + 3
            blank((bare,), i + 3, n if close < 0 else close)
        elif text[i] in "\"'":
            quote, j = text[i], i + 1
            while j < n and text[j] not in (quote, "\n"):
                j += 2 if text[j] == "\\" else 1
            j = min(j, n)
            blank((bare,), i + 1, j)
            end = j + 1 if j < n and text[j] == quote else j
        else:
            i += 1
            continue
        i = max(end, i + 1)
    return "".join(code), "".join(bare)


def closing_index(text: str, start: int, opening: str, closing: str) -> int | None:
    depth = 0
    for index in range(start, len(text)):
        if text[index] == opening:
            depth += 1
        elif text[index] == closing:
            depth -= 1
            if depth == 0:
                return index
    return None


def make_finding(rule: dict, line: int, match: str, message: str, level: str | None = None, replacement: str | None = None) -> dict:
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
