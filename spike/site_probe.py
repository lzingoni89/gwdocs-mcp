from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from urllib.parse import urljoin, urlsplit

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import TimeoutError as PlaywrightTimeout
from playwright.sync_api import sync_playwright

SITE = "https://docs.guidewire.com"
LOGIN_PATHS = {"customers": "/customers-login", "partners": "/partners-login"}
CATALOGUE = "/safeConfig/entity/Doc/many/relations?isInProduction=true"
USER_ENV = "GWDOCS_SITE_USER"
PASSWORD_ENV = "GWDOCS_SITE_PASSWORD"
META = re.compile(r'<meta\s+name="(pdf-link|pdf-title)"\s+content="([^"]*)"', re.IGNORECASE)
PUBLISHED = re.compile(r"Published:\s*([^<]{1,60})")


def bare(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.netloc}{parts.path}"


def scrub(text: str, secrets: list[str]) -> str:
    for secret in secrets:
        if secret:
            text = text.replace(secret, "<redacted>")
    return text


def describe_form(page) -> list[dict]:
    return page.evaluate(
        """() => Array.from(document.querySelectorAll('input, button')).filter(
            e => e.offsetParent !== null).slice(0, 30).map(e => ({
                tag: e.tagName.toLowerCase(), type: e.type || '', name: e.name || '',
                id: e.id || '', placeholder: e.placeholder || '',
                text: (e.innerText || '').trim().slice(0, 40)}))"""
    )


def login(page, kind: str, user: str, password: str, timeout_ms: int) -> bool:
    trail: list[str] = []
    page.on("framenavigated", lambda frame: frame == page.main_frame and trail.append(bare(frame.url)))
    page.goto(f"{SITE}{LOGIN_PATHS[kind]}?redirectTo=/", wait_until="domcontentloaded")
    try:
        page.wait_for_selector("input[type=password]", state="visible", timeout=timeout_ms)
    except PlaywrightTimeout:
        print("login: no password field appeared")
        print("login: at", bare(page.url), "| title:", page.title())
        print("login: form", json.dumps(describe_form(page)))
        return False
    print("login: page", bare(page.url), "| title:", page.title())
    print("login: form", json.dumps(describe_form(page)))
    user_field = page.locator("input[type=email]:visible, input[type=text]:visible, input:not([type]):visible").first
    user_field.fill(user)
    page.locator("input[type=password]:visible").first.fill(password)
    page.locator("input[type=password]:visible").first.press("Enter")
    try:
        page.wait_for_url(re.compile(r"^https://docs\.guidewire\.com/"), timeout=timeout_ms)
    except PlaywrightTimeout:
        print("login: did not return to the documentation site")
        print("login: at", bare(page.url), "| title:", page.title())
        visible = page.evaluate("() => document.body.innerText.slice(0, 600)")
        print("login: text", scrub(" ".join(visible.split()), [user, password]))
        print("login: form", json.dumps(describe_form(page)))
        print("login: trail", " -> ".join(dict.fromkeys(trail)))
        return False
    page.wait_for_load_state("domcontentloaded")
    print("login: trail", " -> ".join(dict.fromkeys(trail)))
    return True


def get_json(request, path: str):
    response = request.get(urljoin(SITE, path))
    if not response.ok:
        return response.status, None
    try:
        return response.status, response.json()
    except (PlaywrightError, ValueError):
        return response.status, None


def library_documents(library: Path) -> list[dict]:
    found = []
    for manifest in sorted(library.glob("*/*/manifest.json")):
        data = json.loads(manifest.read_text(encoding="utf-8"))
        found.append({key: data.get(key) for key in ("doc_id", "version_id", "document_name", "release", "revision", "source_file")})
    return found


def probe_document(request, doc: dict) -> dict:
    url = doc.get("url", "")
    result = {"id": doc.get("id"), "title": doc.get("title"), "url": url}
    page_url = urljoin(SITE, "/" + url.strip("/") + "/")
    response = request.get(page_url)
    result["page_status"] = response.status
    result["page_final"] = bare(response.url)
    headers = response.headers
    result["page_headers"] = {k: headers[k] for k in ("last-modified", "etag", "content-type") if k in headers}
    body = response.text() if response.ok else ""
    result.update({name.lower(): value for name, value in META.findall(body)})
    published = PUBLISHED.search(body)
    result["published"] = published.group(1).strip() if published else None
    link = result.get("pdf-link")
    if link:
        pdf_url = urljoin(page_url, link)
        head = request.fetch(pdf_url, method="GET", headers={"Range": "bytes=0-1023"})
        pdf_headers = head.headers
        result["pdf"] = {
            "url": bare(pdf_url),
            "status": head.status,
            "starts_with_pdf": head.body()[:5] == b"%PDF-" if head.status in (200, 206) else False,
            **{k: pdf_headers[k] for k in ("content-type", "content-length", "content-range", "last-modified", "etag") if k in pdf_headers},
        }
    status, build = get_json(request, f"/api/v2/docs/{doc.get('id')}/build")
    result["build_status"] = status
    result["build"] = json.dumps(build)[:600] if build is not None else None
    status, selectors = get_json(request, f"/api/v2/selectors?docId={doc.get('id')}")
    result["selectors_status"] = status
    result["selectors"] = json.dumps(selectors)[:600] if selectors is not None else None
    return result


def inspect_document(request, doc: dict, out: Path) -> dict:
    doc_id = doc.get("id")
    page_url = urljoin(SITE, "/" + doc.get("url", "").strip("/") + "/")
    response = request.get(page_url)
    body = response.text() if response.ok else ""
    (out / f"{doc_id}.html").write_text(body, encoding="utf-8")
    mentions = sorted({m.group(0) for m in re.finditer(r"[^\s\"'<>]{0,80}pdf[^\s\"'<>]{0,40}", body, re.IGNORECASE)})
    status, build = get_json(request, f"/api/v2/docs/{doc_id}/build")
    (out / f"{doc_id}.build.json").write_text(json.dumps(build, indent=1), encoding="utf-8")
    root = (build or {}).get("root") or ""
    stem = root.rsplit(".", 1)[0]
    candidates = [urljoin(page_url, link) for link in mentions if link.lower().endswith(".pdf")]
    if stem:
        candidates += [urljoin(page_url, f"{stem}.pdf"), urljoin(page_url, f"pdf/{stem}.pdf")]
    probes = []
    for candidate in dict.fromkeys(candidates):
        got = request.fetch(candidate, method="GET", headers={"Range": "bytes=0-1023"})
        headers = got.headers
        probes.append(
            {
                "url": bare(candidate),
                "status": got.status,
                "is_pdf": got.status in (200, 206) and got.body()[:5] == b"%PDF-",
                **{k: headers[k] for k in ("content-type", "content-length", "content-range", "last-modified", "etag") if k in headers},
            }
        )
    return {
        "id": doc_id,
        "page": bare(response.url),
        "status": response.status,
        "size": len(body),
        "pdf_mentions": mentions[:20],
        "build_status": status,
        "root": root,
        "probes": probes,
    }


def survey(request, docs: list[dict], out: Path) -> None:
    rows = []
    saved = 0
    wanted = [d for d in docs if (d.get("language") or {}).get("code", "en") == "en" and not d.get("url", "").startswith("self-managed")]
    for number, doc in enumerate(wanted, 1):
        row = {
            "id": doc.get("id"),
            "title": doc.get("title"),
            "url": doc.get("url"),
            "releases": [r.get("name") for r in doc.get("releases") or []],
            "products": sorted({(p.get("product") or {}).get("name", "") for p in doc.get("platformProductVersions") or []}),
            "versions": sorted({(p.get("version") or {}).get("name", "") for p in doc.get("platformProductVersions") or []}),
            "content_types": [c.get("name") for c in doc.get("contentTypes") or []],
        }
        try:
            status, build = get_json(request, f"/api/v2/docs/{doc.get('id')}/build")
            row["build_status"] = status
            row["build_type"] = (build or {}).get("type")
            root = (build or {}).get("root") or ""
            row["root"] = root
            row["pdf"] = False
            page_url = urljoin(SITE, "/" + doc.get("url", "").strip("/") + "/")
            if root:
                got = request.fetch(urljoin(page_url, f"pdf/{root.rsplit('.', 1)[0]}.pdf"), method="GET", headers={"Range": "bytes=0-15"})
                row["pdf"] = got.status in (200, 206) and got.body()[:5] == b"%PDF-"
                size = got.headers.get("content-range", "").rsplit("/", 1)[-1]
                row["pdf_bytes"] = int(size) if row["pdf"] and size.isdigit() else None
            if not row["pdf"] and saved < 12:
                page = request.get(page_url)
                row["page_status"] = page.status
                if page.ok:
                    (out / f"nopdf-{doc.get('id')}.html").write_text(page.text(), encoding="utf-8")
                    saved += 1
        except PlaywrightError as exc:
            row["error"] = str(exc).splitlines()[0][:120]
        rows.append(row)
        if number % 100 == 0:
            print("survey:", number, "of", len(wanted), flush=True)
            (out / "survey.json").write_text(json.dumps(rows, indent=1), encoding="utf-8")
    (out / "survey.json").write_text(json.dumps(rows, indent=1), encoding="utf-8")
    print("survey:", len(rows), "documents,", sum(1 for r in rows if r.get("pdf")), "with a PDF")


def pick_samples(docs: list[dict], library: list[dict], limit: int) -> list[dict]:
    names = {(item["document_name"] or "").casefold() for item in library}
    english = [d for d in docs if (d.get("language") or {}).get("code", "en") == "en"]
    matching = [d for d in english if (d.get("title") or "").casefold() in names]
    restricted = [d for d in english if not d.get("public")]
    picked: dict[str, dict] = {}
    for doc in matching[:limit] + restricted[:3]:
        picked.setdefault(doc.get("id"), doc)
    return list(picked.values())


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    parser.add_argument("--login", choices=sorted(LOGIN_PATHS), default="customers")
    parser.add_argument("--library", type=Path, default=Path("library"))
    parser.add_argument("--out", type=Path, default=Path("spike/out/site"))
    parser.add_argument("--channel", default="msedge")
    parser.add_argument("--samples", type=int, default=6)
    parser.add_argument("--timeout", type=int, default=60)
    parser.add_argument("--headed", action="store_true")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--inspect", nargs="*", default=[])
    mode.add_argument("--survey", action="store_true")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    user = os.environ.get(USER_ENV, "")
    password = os.environ.get(PASSWORD_ENV, "")
    if not user or not password:
        print(f"error: set {USER_ENV} and {PASSWORD_ENV}", file=sys.stderr)
        return 2
    args.out.mkdir(parents=True, exist_ok=True)
    library = library_documents(args.library)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel=args.channel, headless=not args.headed)
        context = browser.new_context()
        try:
            page = context.new_page()
            if not login(page, args.login, user, password, args.timeout * 1000):
                return 1
            cookies = [{"name": c["name"], "domain": c["domain"], "expires": c.get("expires")} for c in context.cookies(SITE)]
            print("session: cookies", json.dumps(cookies))
            status, info = get_json(context.request, "/userInformation")
            shape = {k: (v if isinstance(v, bool) else type(v).__name__) for k, v in (info or {}).items()}
            print("session: userInformation", status, json.dumps(shape))
            status, docs = get_json(context.request, CATALOGUE)
            if not isinstance(docs, list):
                print("catalogue: unavailable, status", status)
                return 1
            (args.out / "docs.json").write_text(json.dumps(docs, indent=1), encoding="utf-8")
            (args.out / "library.json").write_text(json.dumps(library, indent=1), encoding="utf-8")
            print(
                "catalogue:",
                len(docs),
                "documents,",
                sum(1 for d in docs if d.get("public")),
                "public,",
                sum(1 for d in docs if d.get("internal")),
                "internal",
            )
            if args.survey:
                survey(context.request, docs, args.out)
                return 0
            if args.inspect:
                wanted = [d for d in docs if d.get("id") in args.inspect]
                for doc in wanted:
                    print("inspect:", json.dumps(inspect_document(context.request, doc, args.out)))
                return 0
            samples = [probe_document(context.request, d) for d in pick_samples(docs, library, args.samples)]
            (args.out / "samples.json").write_text(json.dumps(samples, indent=1), encoding="utf-8")
            for sample in samples:
                print("sample:", json.dumps(sample)[:900])
        finally:
            context.close()
            browser.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
