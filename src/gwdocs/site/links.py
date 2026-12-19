"""`site-links.json` in the library: which site document each library document comes from.

    {"documents": {"<doc_id>": {"status": "confirmed", "url": "cloud/is/202607/configpc", "pdf": "ConfigPC.pdf",
                                "etags": {"<site url>": "<ETag of the PDF last imported from it>"}}},
     "discover": {"products": ["PolicyCenter"], "release": "<release, or empty for the newest>"}}

`status` is `proposed`, `ambiguous` (with `candidates`), `unmatched` or `confirmed`; only confirmed links are
updated. The file may be edited by hand: a confirmed entry needs `url` (a relative site path) and `pdf` (a single
file name ending in `.pdf`, the name the download is written under), and `etags` maps URLs to ETag strings (an
empty one, for a PDF the site served without an ETag, never matches).
`discover` holds the options `gwdocs site discover` remembers.

Several commands write the file and some run for hours, so every write happens under a lock file
(`site-links.json.lock`) and a command never writes its link entries over a file that changed since it read it.
"""

import json
import os
import re
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path, PurePosixPath, PureWindowsPath

from gwdocs.registry import _write_atomic

LINKS_FILE = "site-links.json"
CONFIRMED = "confirmed"
PROPOSED = "proposed"
LOCK_WAIT = 10.0  # seconds a writer waits for the lock of another

# The bytes of each links file as this process last read or wrote it, to notice a change made by another command.
_seen: dict[str, bytes | None] = {}


def _raw(path: Path) -> bytes | None:
    """The bytes of the file, or None when there is no such file (a folder of that name is no file)."""
    try:
        return path.read_bytes() if path.is_file() else None
    except FileNotFoundError:
        return None


@contextmanager
def _lock(path: Path) -> Iterator[None]:
    """Hold `<file>.lock`, created exclusively, while the file is checked and replaced."""
    lock = path.with_name(f"{path.name}.lock")
    deadline = time.monotonic() + LOCK_WAIT
    while True:
        try:
            os.close(os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            break
        except (FileExistsError, PermissionError):
            if time.monotonic() >= deadline:
                raise ValueError(f"{path}: another gwdocs command is writing it ({lock.name} exists; remove it if none is running)") from None
            time.sleep(0.05)
    try:
        yield
    finally:
        lock.unlink(missing_ok=True)


def read_links(library: Path) -> dict[str, dict]:
    """The link entries by doc_id; no file is no links, a malformed one is an error."""
    path = Path(library) / LINKS_FILE
    raw = _seen[str(path.resolve())] = _raw(path)
    if raw is None:
        return {}
    try:
        # Line ends are read as text mode reads them, so a parse error names the position it always named.
        data = json.loads(raw.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n"))
    except ValueError as exc:
        raise ValueError(f"{path}: not valid JSON ({exc})") from None
    documents = data.get("documents") if isinstance(data, dict) else None
    if not isinstance(documents, dict) or not all(isinstance(entry, dict) for entry in documents.values()):
        raise ValueError(f'{path}: expected {{"documents": {{"<doc_id>": {{...}}}}}}')
    return documents


_MISSING = object()


def _stored_discover(library: Path):
    """The `discover` value of the file as it is, or `_MISSING` when there is no file or no `discover` key; a file
    that cannot be read or parsed is an error, so remembered options are never taken for absent ones."""
    path = Path(library) / LINKS_FILE
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return _MISSING
    except ValueError as exc:
        raise ValueError(f"{path}: not valid JSON ({exc})") from None
    if not isinstance(data, dict):
        raise ValueError(f'{path}: expected {{"documents": {{"<doc_id>": {{...}}}}}}')
    return data.get("discover", _MISSING)


def _write(library: Path, content, unchanged_since_read: bool) -> None:
    """Replace the file with `content()`, `(link entries, discover value)`, computed under the lock."""
    path = Path(library) / LINKS_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    key = str(path.resolve())
    with _lock(path):
        if unchanged_since_read and key in _seen and _raw(path) != _seen[key]:
            raise ValueError(f"{path}: changed while this command ran; nothing was written, run the command again")
        links, discover = content()
        data: dict = {"documents": dict(sorted(links.items()))}
        if discover is not _MISSING:
            data["discover"] = discover
        _write_atomic(path, json.dumps(data, ensure_ascii=False, indent=2))
        _seen[key] = _raw(path)


def write_links(library: Path, links: dict[str, dict]) -> None:
    """Write the link entries, keeping the remembered `discover` options; refused when the file changed since
    this process read it, so entries another command wrote meanwhile are never lost."""
    _write(library, lambda: (links, _stored_discover(library)), unchanged_since_read=True)


def read_discover(library: Path) -> dict:
    """The remembered `site discover` options: `{"products": [...], "release": "<name or empty>"}`."""
    path = Path(library) / LINKS_FILE
    read_links(library)
    options = _stored_discover(library)
    if options is _MISSING:
        return {"products": [], "release": ""}
    products = options.get("products", []) if isinstance(options, dict) else None
    release = options.get("release", "") if isinstance(options, dict) else None
    if not isinstance(products, list) or not all(isinstance(name, str) for name in products) or not isinstance(release, str):
        raise ValueError(f'{path}: expected "discover": {{"products": ["<product>", ...], "release": "<release or empty>"}}')
    return {"products": list(products), "release": release}


def write_discover(library: Path, options: dict) -> None:
    """Remember the `site discover` options, keeping the link entries."""
    discover = {"products": list(options["products"]), "release": str(options["release"])}
    _write(library, lambda: (read_links(library), discover), unchanged_since_read=False)  # the entries are read under the lock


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


def check_etags(where: str, etags, show_values: bool = True) -> dict[str, str]:
    """`etags` when it maps URLs to ETag strings; otherwise an error about `where` (the value left out unless shown)."""
    if not isinstance(etags, dict) or not all(isinstance(key, str) and isinstance(value, str) for key, value in etags.items()):
        shown = f" {etags!r}" if show_values else ""
        raise ValueError(f"{where} has invalid `etags`{shown}: expected an object of ETag strings by URL")
    return etags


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
        check_etags(where, entry.get("etags", {}), show_values)
        result[doc_id] = entry
    return result
