"""`site-links.json` in the library: which site document each library document comes from.

    {"documents": {"<doc_id>": {"status": "confirmed", "url": "cloud/is/202607/configpc", "pdf": "ConfigPC.pdf",
                                "etags": {"<site url>": "<ETag of the PDF last imported from it>"}}}}

`status` is `proposed`, `ambiguous` (with `candidates`), `unmatched` or `confirmed`; only confirmed links are
updated. The file may be edited by hand: a confirmed entry needs `url` and `pdf`.
"""

import json
from pathlib import Path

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


def confirmed_links(links: dict[str, dict]) -> dict[str, dict]:
    """The confirmed entries; one without a `url` or a `pdf` is an error, since it cannot be updated."""
    result = {}
    for doc_id, entry in sorted(links.items()):
        if entry.get("status") != CONFIRMED:
            continue
        if not entry.get("url") or not entry.get("pdf"):
            raise ValueError(f"{LINKS_FILE}: the confirmed link of {doc_id} needs `url` and `pdf`")
        result[doc_id] = entry
    return result
