"""`site-links.json` in the library: which site document each library document comes from.

    {"documents": {"<doc_id>": {"status": "confirmed", "url": "cloud/is/202607/configpc", "pdf": "ConfigPC.pdf",
                                "etags": {"<site url>": "<ETag of the PDF last imported from it>"}}}}

`status` is `proposed`, `ambiguous` (with `candidates`), `unmatched` or `confirmed`; only confirmed links are
updated. The file may be edited by hand: a confirmed entry needs `url` (a relative site path) and `pdf` (a single
file name ending in `.pdf`, the name the download is written under), and `etags` maps URLs to ETag strings.
"""

import json
import re
from pathlib import Path, PurePosixPath, PureWindowsPath

from gwdocs.registry import _write_atomic

LINKS_FILE = "site-links.json"
CONFIRMED = "confirmed"
PROPOSED = "proposed"


def read_links(library: Path) -> dict[str, dict]:
    """The link entries by doc_id; no file is no links, a malformed one is an error."""
    path = Path(library) / LINKS_FILE
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise ValueError(f"{path}: not valid JSON ({exc})") from None
    documents = data.get("documents") if isinstance(data, dict) else None
    if not isinstance(documents, dict) or not all(isinstance(entry, dict) for entry in documents.values()):
        raise ValueError(f'{path}: expected {{"documents": {{"<doc_id>": {{...}}}}}}')
    return documents


def write_links(library: Path, links: dict[str, dict]) -> None:
    path = Path(library) / LINKS_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    _write_atomic(path, json.dumps({"documents": dict(sorted(links.items()))}, ensure_ascii=False, indent=2))


_RESERVED = frozenset({"con", "prn", "aux", "nul", *(f"com{n}" for n in range(10)), *(f"lpt{n}" for n in range(10))})
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


def is_pdf_name(name) -> bool:
    """A single file name ending in `.pdf`: no folder, drive, `..`, control character or Windows device name
    (`NUL .pdf`, `COM¹.pdf` and `CONIN$.pdf` too, as `PureWindowsPath.is_reserved` reports them)."""
    if not isinstance(name, str) or _CONTROL.search(name) or any(char in name for char in '/\\:*?"<>|'):
        return False
    if name != name.strip() or name.endswith(".") or PurePosixPath(name).name != name or PureWindowsPath(name).name != name:
        return False
    if PureWindowsPath(name).is_reserved():
        return False
    stem = name[: -len(".pdf")]
    return name.casefold().endswith(".pdf") and stem.strip(".") != "" and stem.split(".")[0].casefold() not in _RESERVED


def is_site_path(url) -> bool:
    """A document URL relative to the site, exactly as the catalogue stores it: no scheme, host, `..` segment,
    backslash, or slash at either end (the site ids of the catalogue are looked up by this spelling)."""
    if not isinstance(url, str) or not url or url != url.strip() or _CONTROL.search(url):
        return False
    if "\\" in url or ":" in url:
        return False
    return all(segment not in ("", ".", "..") for segment in url.split("/"))


def confirmed_links(links: dict[str, dict], show_values: bool = True) -> dict[str, dict]:
    """The confirmed entries; one that cannot be updated safely is an error naming the document.

    `show_values=False` leaves the refused value out of the message, for entries nobody typed on this command line.
    """
    result = {}

    def shown(value) -> str:
        return f" {value!r}" if show_values else ""

    for doc_id, entry in sorted(links.items()):
        if entry.get("status") != CONFIRMED:
            continue
        where = f"{LINKS_FILE}: the confirmed link of {doc_id}"
        if not entry.get("url") or not entry.get("pdf"):
            raise ValueError(f"{where} needs `url` and `pdf`")
        if not is_site_path(entry["url"]):
            raise ValueError(f"{where} has an invalid `url`{shown(entry['url'])}: expected a relative site path such as cloud/is/202607/configpc")
        if not is_pdf_name(entry["pdf"]):
            raise ValueError(f"{where} has an invalid `pdf`{shown(entry['pdf'])}: expected a single file name ending in .pdf")
        etags = entry.get("etags", {})
        if not isinstance(etags, dict) or not all(isinstance(key, str) and isinstance(value, str) for key, value in etags.items()):
            raise ValueError(f"{where} has invalid `etags`{shown(etags)}: expected an object of ETag strings by URL")
        result[doc_id] = entry
    return result
