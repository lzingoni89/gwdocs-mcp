"""The documentation site's catalogue and the link between a library document and a site document.

Nothing here touches the network: the callers pass what the site answered. A site document is a book at one
version (`cloud/is/202607/configpc`); its PDF is `<url>/pdf/<name>.pdf`, named like the PDF the library kept.
"""

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from email.utils import parsedate_to_datetime
from urllib.parse import quote

SITE = "https://docs.guidewire.com"
CATALOGUE_PATH = "/safeConfig/entity/Doc/many/relations?isInProduction=true"

# Words the site and the PDF covers add or drop freely: "Gosu Reference Guide" is "Gosu Reference" on the site.
_TITLE_NOISE = frozenset({"guide", "guidewire", "insurancesuite", "the"})

# Old self-managed versions, the legacy portal and translations: not what `site discover` follows.
EXCLUDED_PREFIXES = ("self-managed", "portal", "l10n")


@dataclass(frozen=True)
class SiteDoc:
    id: str
    title: str
    url: str
    versions: tuple[str, ...]
    language: str
    products: tuple[str, ...] = ()
    releases: tuple[str, ...] = ()


@dataclass(frozen=True)
class PdfInfo:
    """A PDF the site serves: `etag` changes when the site publishes the document again."""

    url: str
    etag: str
    last_modified: str


def _names(entries, key: str | None = None) -> tuple[str, ...]:
    """The `name` of each entry (of its `key` object when given), without blanks or repeats, in order."""
    names: list[str] = []
    for entry in entries if isinstance(entries, list) else []:
        item = entry.get(key) if key is not None and isinstance(entry, dict) else entry
        name = item.get("name") if isinstance(item, dict) else None
        if name and str(name) not in names:
            names.append(str(name))
    return tuple(names)


def parse_catalogue(payload) -> list[SiteDoc]:
    """The documents of the site's catalogue answer; entries without an id or a URL are left out."""
    if not isinstance(payload, list):
        raise ValueError("the site catalogue is not a list of documents")
    docs = []
    for item in payload:
        if not isinstance(item, dict) or not item.get("id") or not item.get("url"):
            continue
        versions = []
        for entry in item.get("platformProductVersions") or []:
            version = entry.get("version") if isinstance(entry, dict) else None
            name = version.get("name") if isinstance(version, dict) else None
            if name and name not in versions:
                versions.append(str(name))
        platform = item.get("platformProductVersions") or []
        language = item.get("language")
        docs.append(
            SiteDoc(
                id=str(item["id"]),
                title=str(item.get("title") or ""),
                url=str(item["url"]).strip("/"),
                versions=tuple(versions),
                language=str(language.get("code") or "en") if isinstance(language, dict) else "en",
                products=_names(platform, "product"),
                releases=_names(item.get("releases") or []),
            )
        )
    return docs


def newest_release(docs: Iterable[SiteDoc]) -> str | None:
    """The newest release of the catalogue: the site names its releases in alphabetical order (Aspen ... Revelstoke)."""
    names = {name for doc in docs for name in doc.releases}
    return max(names, key=lambda name: (name.casefold(), name)) if names else None


def build_path(site_id: str) -> str:
    return f"/api/v2/docs/{quote(site_id, safe='')}/build"


def pdf_name(build) -> str | None:
    """The PDF a document's build record names: its DITA map `root` without the extension, as `.pdf`."""
    root = build.get("root") if isinstance(build, dict) else None
    if not isinstance(root, str) or not root:
        return None
    return re.sub(r"\.[^./\\]*$", "", root) + ".pdf"


def _product_key(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.casefold())


def _excluded(url: str) -> bool:
    return any(url == prefix or url.startswith(f"{prefix}/") for prefix in EXCLUDED_PREFIXES)


def _union(rows: list[SiteDoc], field: str) -> tuple[str, ...]:
    names = list(getattr(rows[0], field))
    for row in rows[1:]:
        for name in getattr(row, field):
            if name not in names:
                names.append(name)
    return tuple(names)


def _merged(rows: list[SiteDoc]) -> SiteDoc:
    """One document from the catalogue rows of one URL: the first row's id and title, the names of every row."""
    if len(rows) == 1:
        return rows[0]
    return replace(rows[0], versions=_union(rows, "versions"), products=_union(rows, "products"), releases=_union(rows, "releases"))


def discoverable(docs: Iterable[SiteDoc], products: Iterable[str], release: str | None, known_urls) -> list[SiteDoc]:
    """The English documents outside the excluded paths, of `release` or of no release, whose URL is not in
    `known_urls`, and of one of `products` (ignoring case, spaces and punctuation); ordered by URL. The rows of one
    URL are one document: the first row's id and title with the products, versions and releases of all of them."""
    wanted = {_product_key(name) for name in products} - {""}
    rows: dict[str, list[SiteDoc]] = {}
    for doc in docs:
        if doc.language != "en" or _excluded(doc.url) or doc.url in known_urls:
            continue
        if doc.releases and release not in doc.releases:
            continue
        rows.setdefault(doc.url, []).append(doc)
    found = [doc for doc in map(_merged, rows.values()) if wanted & {_product_key(name) for name in doc.products}]
    return sorted(found, key=lambda doc: doc.url)


def title_key(title: str) -> str:
    """A title reduced to its distinctive words, so the cover name and the site title of one book compare equal."""
    words = re.findall(r"[a-z0-9]+", title.casefold())
    return " ".join(word for word in words if word not in _TITLE_NOISE)


def normalize_release(release) -> str:
    """The release as the site spells versions: `2026.07.0` is `2026.07`; `Latest` and no release are empty."""
    text = str(release or "").strip()
    if text.casefold() == "latest":
        return ""
    match = re.fullmatch(r"(\d{4}\.\d{2})\.\d+", text)
    return match.group(1) if match else text


def site_path(url: str) -> str:
    """A document URL as the catalogue stores it, from that form or from a full address of the site. The site
    address is removed only when it is the whole text or is followed by `/`, `?` or `#`, so another host that
    starts like it is kept and then refused as a site path."""
    text = url.strip()
    if text.startswith(SITE) and text[len(SITE) : len(SITE) + 1] in ("", "/", "?", "#"):
        text = text[len(SITE) :]
    return text.split("?")[0].split("#")[0].strip("/")


def pdf_url(doc_url: str, name: str) -> str:
    return f"{SITE}/{quote(doc_url.strip('/'))}/pdf/{quote(name)}"


def selectors_path(site_id: str) -> str:
    return f"/api/v2/selectors?docId={quote(site_id, safe='')}"


def modified_date(last_modified: str) -> str:
    """The ISO date of a `Last-Modified` header, or an empty string."""
    try:
        return parsedate_to_datetime(last_modified).date().isoformat()
    except (TypeError, ValueError):
        return ""


def _candidate(doc: SiteDoc) -> dict:
    return {"site_id": doc.id, "url": doc.url, "title": doc.title, "versions": list(doc.versions)}


def propose(document: dict, site_docs: Iterable[SiteDoc], pdf_info: Callable[[str, str], PdfInfo | None]) -> dict:
    """The link entry of a library document (its manifest): `proposed`, `ambiguous` or `unmatched`.

    A candidate is an English site document with the same title words that serves a PDF named like the library's
    `source_file`. Several candidates are narrowed by the release and then by the publication date matching the
    library revision. The PDF's ETag is recorded only when that date matches and the library's release is known and
    is one of the candidate's versions, which is when the library already holds what the site serves; otherwise no
    ETag is recorded, so the first update downloads the PDF and its SHA-256 decides whether it is new.
    """
    name = str(document.get("source_file") or "")
    key = title_key(str(document.get("document_name") or ""))
    found: list[tuple[SiteDoc, PdfInfo]] = []
    if name and key:
        for doc in site_docs:
            if doc.language == "en" and title_key(doc.title) == key:
                info = pdf_info(doc.url, name)
                if info is not None:
                    found.append((doc, info))
    if not found:
        return {"status": "unmatched", "pdf": name}
    chosen = found
    release = normalize_release(document.get("release"))
    revision = str(document.get("revision") or "")
    if len(chosen) > 1 and release:
        chosen = [item for item in chosen if release in item[0].versions] or chosen
    if len(chosen) > 1 and revision:
        chosen = [item for item in chosen if modified_date(item[1].last_modified) == revision] or chosen
    if len(chosen) > 1:
        return {"status": "ambiguous", "pdf": name, "candidates": [_candidate(doc) for doc, _ in chosen]}
    doc, info = chosen[0]
    held = bool(release) and release in doc.versions and bool(revision) and modified_date(info.last_modified) == revision
    etags = {doc.url: info.etag} if held and info.etag else {}
    return {"status": "proposed", **_candidate(doc), "pdf": name, "etags": etags}


def _version_rank(label: str) -> tuple[int, ...]:
    return tuple(int(number) for number in re.findall(r"\d+", label))


def newest_version(selectors, current_url: str) -> tuple[str, str] | None:
    """`(label, url)` of the newest version of a document when it is newer than the one at `current_url`.

    `selectors` is the site's version selector of the document; versions without a number (`latest`) and a
    selector that does not list the current URL give no answer.
    """
    matching = selectors.get("matchingVersionSelector") if isinstance(selectors, dict) else None
    versions = matching.get("allVersions") if isinstance(matching, dict) else None
    current = current_url.strip("/")
    ranked = []
    for item in versions or []:
        if not isinstance(item, dict):
            continue
        label = str(item.get("label") or "")
        url = str(item.get("url") or "").strip("/")
        rank = _version_rank(label)
        if rank and url:
            ranked.append((rank, label, url))
    here = [rank for rank, _, url in ranked if url == current]
    if not here:
        return None
    rank, label, url = max(ranked)
    return (label, url) if rank > max(here) else None
