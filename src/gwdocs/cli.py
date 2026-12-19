"""`gwdocs` command line: ingest PDFs, keep the index in sync with the library, search and read it back.

Startup stays fast: Docling (via `gwdocs.ingest`) and sentence-transformers/torch are only loaded by the
commands that convert PDFs or embed text.
"""

import argparse
import hashlib
import json
import logging
import os
import sqlite3
import sys
import tempfile
import time
from contextlib import ExitStack, closing, redirect_stdout
from dataclasses import asdict
from pathlib import Path

from gwdocs.config import library_dir
from gwdocs.index import (
    SearchIndexError,
    get_page,
    get_section,
    list_documents,
    open_index,
    rebuild_vectors,
    search,
    update_metadata,
    upgrade_index,
)
from gwdocs.index.retrieve import safe_join
from gwdocs.index.schema import INDEX_FORMAT
from gwdocs.index.versions import version_rank
from gwdocs.registry import (
    apply_product_map,
    normalize_products,
    read_manifest,
    read_product_map,
    register_version,
    remember_products,
    remove_document_version,
    scan_library,
    set_products,
    stale_versions,
    sync_library,
)
from gwdocs.rules import (
    METADATA_KINDS,
    METADATA_SCHEMAS,
    PCF,
    SOURCE_LANGUAGES,
    STUDIO_SOURCE_LANGUAGES,
    ImportedSchema,
    MissingSchemaError,
    NoPcfSchemaError,
    NoStudioRulesetError,
    NoStudioSchemasError,
    check_all,
    current_ruleset,
    import_plugin,
    import_studio,
    language_of,
    list_pcf_schemas,
    list_rulesets,
    metadata_kind,
    pcf_metadata_schema,
    ruleset_language,
    studio_metadata_schema,
    validate_imported,
)
from gwdocs.site.catalogue import (
    CATALOGUE_PATH,
    build_path,
    discoverable,
    newest_release,
    newest_version,
    parse_catalogue,
    pdf_name,
    propose,
    selectors_path,
    site_path,
)
from gwdocs.site.links import (
    CONFIRMED,
    LINKS_FILE,
    PROPOSED,
    check_etags,
    confirmed_links,
    is_pdf_name,
    is_site_path,
    read_discover,
    read_links,
    write_discover,
    write_links,
)
from gwdocs.site.session import BROWSERS, SiteError

SNIPPET_CHARS = 300


def make_embedder():
    """The embedder used by every command that embeds text; tests replace it with a fake."""
    from gwdocs.index.embed import SentenceTransformerEmbedder

    return SentenceTransformerEmbedder()


def ingest_pdf(pdf_path, out_root, pages=None, products=None) -> Path:
    """`gwdocs.ingest.pipeline.ingest_pdf`, imported on first use because it loads Docling."""
    from gwdocs.ingest.pipeline import ingest_pdf as run

    return run(pdf_path, out_root, pages=pages, products=products)


def pdf_doc_id(pdf_path) -> str:
    """The doc_id `ingest_pdf` gives a PDF, read from its cover by the pipeline's `read_metadata`; imported on first use."""
    import pymupdf

    from gwdocs.ingest.metadata import read_metadata

    with pymupdf.open(pdf_path) as pdf:
        return read_metadata(pdf, Path(pdf_path)).doc_id


def pipeline_version() -> str:
    from gwdocs.ingest.version import PIPELINE_VERSION

    return PIPELINE_VERSION


def quality_report(version_dir) -> dict:
    from gwdocs.ingest.quality import quality_report as report

    return report(version_dir)


def open_site_session(browser):
    """`gwdocs.site.session.open_session`: a logged-in session on the documentation site; tests replace it with a fake."""
    from gwdocs.site.session import open_session

    return open_session(browser)


class CommandError(Exception):
    """A user-facing failure: printed as `error: ...` with exit status 1."""


# --- helpers -------------------------------------------------------------------------------------


def _library(args) -> Path:
    return Path(args.library).resolve() if args.library else library_dir()


def _index_file(library: Path) -> Path:
    override = os.environ.get("GWDOCS_INDEX")
    return Path(override).resolve() if override else library / "index.sqlite"


def _connect(args):
    # sqlite3.Connection's own context manager only commits; this one closes.
    return closing(open_index(_index_file(_library(args))))


def _print_json(data) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2, default=str))


def _table(rows: list[list[str]], header: list[str]) -> None:
    widths = [max(len(str(row[i])) for row in [header, *rows]) for i in range(len(header))]
    for row in [header, *rows]:
        print("  ".join(str(cell).ljust(width) for cell, width in zip(row, widths)).rstrip())


def _version_dir(library: Path, version_key: str) -> Path:
    """`<library>/<doc_id>/<version_id>` for a version key, refusing paths outside the library."""
    target = safe_join(library, version_key)
    if len(target.relative_to(library).parts) != 2 or not (target / "manifest.json").is_file():
        raise CommandError(f"no document version {version_key!r} in {library}")
    return target


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _pdf_paths(paths: list[str], recursive: bool) -> tuple[list[Path], list[str]]:
    """PDF files named directly or found in folders (`*.pdf`), in order without repeats, plus errors."""
    found: dict[Path, None] = {}
    errors = []
    for name in paths:
        path = Path(name)
        if path.is_dir():
            pdfs = sorted(p for p in (path.rglob("*.pdf") if recursive else path.glob("*.pdf")) if p.is_file())
            if not pdfs:
                errors.append(f"{path}: no PDF files")
            found.update(dict.fromkeys(p.resolve() for p in pdfs))
        elif path.is_file():
            found[path.resolve()] = None
        else:
            errors.append(f"{path}: not found")
    return list(found), errors


def _ingested_version(library: Path, sha256: str, pages: list[int] | None, current_pipeline: str) -> Path | None:
    """A library version built from this exact PDF, pipeline version and page selection."""
    for version_dir in scan_library(library):
        try:
            manifest = read_manifest(version_dir)
        except (OSError, ValueError):
            continue
        if manifest.get("source_sha256") != sha256 or manifest.get("pipeline_version") != current_pipeline:
            continue
        wanted = pages if pages else list(range(1, int(manifest.get("page_count") or 0) + 1))
        if manifest.get("pages_converted") == wanted:
            return version_dir
    return None


def _counts(version_dir: Path) -> tuple[int, int]:
    counts = read_manifest(version_dir).get("counts", {})
    return counts.get("blocks", 0), counts.get("images_kept", 0)


def _pages(text: str) -> list[int]:
    try:
        pages = sorted({int(part) for part in text.split(",") if part.strip()})
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected comma-separated page numbers, got {text!r}") from None
    if not pages or pages[0] < 1:
        raise argparse.ArgumentTypeError("pages are 1-based numbers")
    return pages


def _limit(text: str) -> int:
    try:
        limit = int(text)
    except ValueError:
        limit = 0
    if limit < 1:
        raise argparse.ArgumentTypeError(f"expected a whole number of 1 or more, got {text!r}")
    return limit


def _flatten(prefix: str, value) -> list[tuple[str, str]]:
    if isinstance(value, dict):
        return [line for key, item in value.items() for line in _flatten(f"{prefix}.{key}" if prefix else key, item)]
    if isinstance(value, list):
        shown = ", ".join(map(str, value[:20])) + (f", ... ({len(value)} total)" if len(value) > 20 else "")
        return [(prefix, f"[{shown}]")]
    return [(prefix, str(value))]


# --- commands ------------------------------------------------------------------------------------


def _ingest_pdfs(library: Path, pdfs: list[Path], product_map: dict, products=None, pages=None, force=False, index=True) -> list[str]:
    """Convert and index each PDF, printing one line per PDF; returns the PDFs that failed."""
    current_pipeline = pipeline_version()
    failures = []
    conn = embedder = None
    try:
        for pdf in pdfs:
            started = time.perf_counter()
            try:
                version_dir = None if force else _ingested_version(library, _sha256(pdf), pages, current_pipeline)
                if version_dir is not None:
                    status = "unchanged"
                    if products is not None:
                        set_products(version_dir, products)
                else:
                    status = "ingested"
                    version_dir = Path(ingest_pdf(pdf, library, pages=pages, products=products))
                manifest = read_manifest(version_dir)
                # Explicit --product tags win and are remembered for the document's future versions.
                if products is not None:
                    remember_products(library, manifest["doc_id"], products)
                else:
                    apply_product_map(library, version_dir, product_map)
                if index:
                    if conn is None:
                        conn, embedder = open_index(_index_file(library)), make_embedder()
                    result = register_version(conn, version_dir, embedder, force=force)
                    status = result["status"]
                    if status == "duplicate":
                        status += f" of {result['duplicate_of']}"
                blocks, images = _counts(version_dir)
                print(
                    f"{manifest['doc_id']}/{manifest['version_id']}  {status}  blocks={blocks} images={images}  {time.perf_counter() - started:.1f}s  ({pdf.name})",
                    flush=True,
                )
            except Exception as exc:  # one broken PDF must not stop the batch
                logging.getLogger(__name__).debug("ingest failed", exc_info=True)
                print(f"error: {pdf}: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
                failures.append(str(pdf))
    finally:
        if conn is not None:
            conn.close()
    return failures


def cmd_ingest(args) -> int:
    library = _library(args)
    pdfs, failures = _pdf_paths(args.paths, args.recursive)
    for error in failures:
        print(f"error: {error}", file=sys.stderr)
    products = normalize_products(args.product) if args.product else None
    product_map = read_product_map(library)  # a malformed map fails before any conversion
    failures += _ingest_pdfs(library, pdfs, product_map, products=products, pages=args.pages, force=args.force, index=not args.no_index)
    if failures:
        print(f"{len(failures)} failed", file=sys.stderr)
    return 1 if failures else 0


def _print_report(report: dict, as_json: bool) -> int:
    if as_json:
        _print_json(report)
    else:
        for status in ("indexed", "reindexed", "unchanged", "removed"):
            for key in report[status]:
                print(f"{status}  {key}")
        for item in report["duplicate"]:
            print(f"duplicate  {item['version_key']}  (same PDF as {item['duplicate_of']})")
        for item in report["errors"]:
            print(f"error  {item['path']}  {item['error']}")
        print(", ".join(f"{len(items)} {status}" for status, items in report.items()))
    return 1 if report["errors"] else 0


def cmd_sync(args) -> int:
    with _connect(args) as conn:
        return _print_report(sync_library(conn, _library(args), make_embedder(), force=args.force), args.json)


def cmd_reindex(args) -> int:
    with _connect(args) as conn:
        embedder = make_embedder()
        if args.rebuild_vectors:
            print(f"rebuilt vectors for {rebuild_vectors(conn, embedder)} chunks")
            return 0
        if upgrade_index(conn, embedder):
            print(f"upgrading the index to format v{INDEX_FORMAT}: re-indexing every version (cached embeddings are reused)", file=sys.stderr, flush=True)
        return _print_report(sync_library(conn, _library(args), embedder, force=True), args.json)


def cmd_list(args) -> int:
    with _connect(args) as conn:
        docs = list_documents(conn)
    if args.json:
        _print_json(docs)
        return 0
    if not docs:
        print("no documents indexed")
        return 0
    rows = [[d["version_key"], d["status"], d["release"] or "-", d["revision"] or "-", ", ".join(d["products"]) or "-", d["pipeline_version"] or "-", d["chunks"]] for d in docs]
    _table(rows, ["VERSION", "STATUS", "RELEASE", "REVISION", "PRODUCTS", "PIPELINE", "CHUNKS"])
    return 0


def cmd_search(args) -> int:
    product = normalize_products([args.product])[0] if args.product else None
    with _connect(args) as conn:
        hits = search(
            conn,
            args.query,
            make_embedder(),
            doc_id=args.doc,
            release=args.release,
            product=product,
            include_superseded=args.all_versions,
            limit=args.limit,
        )
    if args.json:
        _print_json([asdict(hit) for hit in hits])
        return 0
    if not hits:
        print("no results")
    for rank, hit in enumerate(hits, start=1):
        pages = f"p{hit.page_start}" if hit.page_start == hit.page_end else f"pp{hit.page_start}-{hit.page_end}"
        snippet = " ".join(hit.text.split())
        if len(snippet) > SNIPPET_CHARS:
            snippet = snippet[:SNIPPET_CHARS].rstrip() + "..."
        print(f"{rank}. [{hit.score:.4f}] {hit.document_name} {hit.release or ''} ({hit.version_key})".rstrip())
        print(f"   {' > '.join(hit.section_path)}  {pages}  section_id={hit.section_id}")
        print(f"   {snippet}\n")
    return 0


def cmd_section(args) -> int:
    with _connect(args) as conn:
        section = get_section(conn, args.section_id, include_subsections=not args.no_subsections)
    print(section["markdown"])
    return 0


def cmd_page(args) -> int:
    with _connect(args) as conn:
        page = get_page(conn, args.version_key, args.page)
    print(page["markdown"])
    return 0


def cmd_check(args) -> int:
    target = Path(args.target)
    version_dir = target if (target / "manifest.json").is_file() else _version_dir(_library(args), args.target)
    report = quality_report(version_dir)
    if args.json:
        _print_json(report)
    else:
        for key, value in _flatten("", report):
            print(f"{key}: {value}")
    return 0


def _doc_versions(library: Path, doc_id: str) -> list[Path]:
    versions = []
    for version_dir in scan_library(library):
        try:
            if read_manifest(version_dir).get("doc_id") == doc_id:
                versions.append(version_dir)
        except (OSError, ValueError):
            continue
    return versions


def cmd_products(args) -> int:
    library = _library(args)
    version_dir = _version_dir(library, args.version_key)
    doc_id = read_manifest(version_dir)["doc_id"]
    # Tags belong to the document: remember them for future versions and retag the ones on disk.
    products = remember_products(library, doc_id, args.set)
    others = [other for other in _doc_versions(library, doc_id) if other != version_dir]
    with _connect(args) as conn:
        for other in others:
            set_products(other, products)
            update_metadata(conn, other, read_manifest(other))
        set_products(version_dir, products)
        indexed = update_metadata(conn, version_dir, read_manifest(version_dir))
    print(f"{args.version_key}: products = {', '.join(products) or '(none)'}")
    if others:
        print(f"also tagged {len(others)} other version(s) of {doc_id}")
    if not indexed:
        print("not indexed yet; run `gwdocs sync` to index it")
    return 0


def cmd_remove(args) -> int:
    if args.delete_files and not args.yes:
        print(f"refusing to delete the files of {args.version_key} without --yes", file=sys.stderr)
        return 1
    with _connect(args) as conn:
        result = remove_document_version(conn, _library(args), args.version_key, delete_files=args.delete_files)
    print(f"{result['version_key']}: {'removed from index' if result['removed_from_index'] else 'was not indexed'}{', files deleted' if result['deleted_files'] else ''}")
    return 0


def cmd_stale(args) -> int:
    current = pipeline_version()
    stale = stale_versions(_library(args), current)
    if not stale:
        print(f"no stale versions (pipeline version {current})")
    for item in stale:
        source = "source.pdf" if item["source_pdf"] else "needs the original PDF"
        print(f"{item['version_key']}  pipeline={item['pipeline_version'] or '-'}  {source}")
    return 0


def cmd_reingest_stale(args) -> int:
    library = _library(args)
    stale = stale_versions(library, pipeline_version())
    if not stale:
        print("no stale versions")
        return 0
    if not args.yes:
        for item in stale:
            source = "would re-ingest from source.pdf" if item["source_pdf"] else "needs the original PDF"
            print(f"{item['version_key']}  {source}")
        print("dry run; pass --yes to re-ingest")
        return 0
    product_map = read_product_map(library)
    failures = 0
    conn = embedder = None
    try:
        for item in stale:
            if item["source_pdf"] is None:
                print(f"{item['version_key']}  skipped: needs the original PDF (gwdocs ingest <pdf>)")
                continue
            started = time.perf_counter()
            try:
                # Keep a partial version partial: re-convert the same pages.
                pages = read_manifest(item["version_dir"]).get("pages_converted")
                version_dir = Path(ingest_pdf(item["source_pdf"], library, pages=pages))
                apply_product_map(library, version_dir, product_map)
                if conn is None:
                    conn, embedder = open_index(_index_file(library)), make_embedder()
                status = register_version(conn, version_dir, embedder)["status"]
                print(f"{item['version_key']}  {status}  {time.perf_counter() - started:.1f}s", flush=True)
            except Exception as exc:  # keep going with the other versions
                print(f"error: {item['version_key']}: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
                failures += 1
    finally:
        if conn is not None:
            conn.close()
    return 1 if failures else 0


def cmd_rules_import(args) -> int:
    source = Path(args.source)
    result = import_studio(source, _library(args)) if source.is_dir() else import_plugin(source, _library(args))
    ruleset = result["ruleset"]
    for warning in [*ruleset["warnings"], *result.get("pcf_warnings", [])]:
        print(f"warning: {warning}", file=sys.stderr)
    print(
        f"{ruleset['language']}/{ruleset['version']}  {result['status']}  rules={len(ruleset['rules'])}"
        f" reference_rules={len(ruleset['reference_rules'])} internal_api={len(ruleset['internal_api'])}"
        f" warnings={len(ruleset['warnings'])}"
    )
    if result.get("pcf"):
        print(f"pcf/{result['pcf']['schema']['product']}  {result['pcf']['status']}  schema={METADATA_SCHEMAS[PCF]}")
    return 0


def cmd_rules_list(args) -> int:
    library = _library(args)
    rulesets = list_rulesets(library)
    if args.json:
        _print_json(rulesets)
        return 0
    if not rulesets:
        print("no rulesets imported")
    else:
        rows = [[r["language"], r["version"], r["status"], r["imported_at"] or "-", r["rules"], r["reference_rules"], r["internal_api"], r["warnings"]] for r in rulesets]
        _table(rows, ["LANGUAGE", "VERSION", "STATUS", "IMPORTED", "RULES", "REFERENCE", "INTERNAL_API", "WARNINGS"])
    schemas = list_pcf_schemas(library)
    if schemas:
        print("PCF schemas:")
        rows = [[s.get("product"), s.get("product_code") or "-", s.get("app_version") or "-", s.get("imported_at") or "-"] for s in schemas]
        _table(rows, ["PRODUCT", "CODE", "APP_VERSION", "IMPORTED"])
    return 0


def cmd_rules_check(args) -> int:
    path = Path(args.file)
    if not path.is_file():
        raise CommandError(f"{args.file}: not found")
    language = args.language or language_of(path)
    if language is None:
        raise CommandError(f"{args.file}: cannot tell the language from the extension; pass --language java or --language gosu")
    library = _library(args)
    ruleset = current_ruleset(library, ruleset_language(language))
    studio = current_ruleset(library, "studio") if language in STUDIO_SOURCE_LANGUAGES else None
    product = normalize_products([args.product])[0] if args.product else None
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    result = check_all(ruleset, studio, text, language, product=product, path=path.resolve().as_posix(), style=args.style)
    findings = result["findings"]
    if args.json:
        _print_json(result)
        return 1 if findings else 0
    if not findings:
        print("no findings")
    for finding in findings:
        replacement = f"  -> {finding['replacement']}" if finding.get("replacement") else ""
        print(f"{args.file}:{finding['line']}  {finding['level']}  {finding['rule_id']}  {finding['message']}{replacement}")
    return 1 if findings else 0


IMPORT_AGAIN = "import the application directory again with `gwdocs rules import <application directory>`"


def _validate_file(schema: ImportedSchema, path: Path) -> dict:
    try:
        return validate_imported(schema, path.read_bytes())
    except MissingSchemaError as exc:
        raise CommandError(f"{exc}; {IMPORT_AGAIN}") from None


def _validate_pcf(args, path: Path, library: Path) -> tuple[dict, str]:
    try:
        schema = pcf_metadata_schema(library, args.product)
    except NoPcfSchemaError:
        raise CommandError(f"no PCF schema imported into {library}; import an application directory with `gwdocs rules import <application directory>`") from None
    result = _validate_file(schema, path)
    return result, " ".join(str(part) for part in (result["product"], schema.origin.get("app_version")) if part)


def cmd_rules_validate(args) -> int:
    path = Path(args.file)
    if not path.is_file():
        raise CommandError(f"{args.file}: not found")
    kind = args.kind or metadata_kind(path)
    if kind is None:
        raise CommandError(f"{args.file}: cannot tell the metadata kind from the extension; pass --kind entity, --kind typelist or --kind pcf")
    library = _library(args)
    if kind == PCF:
        result, source = _validate_pcf(args, path, library)
    else:
        result = _validate_studio_metadata(path, library, kind)
        source = f"studio {result['version']}"
    if args.json:
        _print_json(result)
    elif result["valid"]:
        print(f"{args.file}: valid (schema {result['schema']}, {source})")
    else:
        for error in result["errors"]:
            print(f"{args.file}:{error['line']}:{error['column']}: {error['message']}")
    return 0 if result["valid"] else 1


def _validate_studio_metadata(path: Path, library: Path, kind: str) -> dict:
    studio = current_ruleset(library, "studio")
    try:
        schema = studio_metadata_schema(library, studio, kind)
    except NoStudioRulesetError:
        raise CommandError(f"no Guidewire Studio ruleset imported into {library}; import one with `gwdocs rules import <application directory>`") from None
    except NoStudioSchemasError as exc:
        raise CommandError(f"the Guidewire Studio ruleset {exc.version} has no metadata schemas; {IMPORT_AGAIN}") from None
    return _validate_file(schema, path)


def _library_documents(library: Path) -> dict[str, dict]:
    """The manifest of the latest imported version of each document, by doc_id."""
    latest: dict[str, tuple[tuple, dict]] = {}
    for version_dir in scan_library(library):
        try:
            manifest = read_manifest(version_dir)
        except (OSError, ValueError):
            continue
        doc_id = manifest.get("doc_id")
        if not doc_id:
            continue
        rank = version_rank(manifest.get("imported_at") or manifest.get("ingested_at"), f"{doc_id}/{manifest.get('version_id', '')}")
        if doc_id not in latest or rank > latest[doc_id][0]:
            latest[doc_id] = (rank, manifest)
    return {doc_id: manifest for doc_id, (_, manifest) in sorted(latest.items())}


def _strings(value) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [text for key, item in value.items() for text in (*_strings(key), *_strings(item))]
    if isinstance(value, (list, tuple)):
        return [text for item in value for text in _strings(item)]
    return []


def _carries_credentials(session, proposal: dict) -> bool:
    """Whether scrubbing the proposal (its JSON or any of its texts) changes it, so it holds a credential."""
    text = json.dumps(proposal, ensure_ascii=False)
    return session.scrub(text) != text or any(session.scrub(item) != item for item in _strings(proposal))


def cmd_site_link(args) -> int:
    library = _library(args)
    documents = _library_documents(library)
    links = read_links(library)
    pending = [doc_id for doc_id in documents if links.get(doc_id, {}).get("status") != CONFIRMED]
    if pending:
        with open_site_session(args.browser) as session:
            site_docs = parse_catalogue(session.json(CATALOGUE_PATH))
            for doc_id in pending:
                proposal = propose(documents[doc_id], site_docs, session.pdf_info)
                if _carries_credentials(session, proposal):
                    print(session.scrub(f"{doc_id}: the site URL of its candidate carries the credentials; stored as unmatched"), file=sys.stderr, flush=True)
                    proposal = {"status": "unmatched", "pdf": proposal.get("pdf", "")}
                links[doc_id] = proposal
        write_links(library, links)
    if args.json:
        _print_json({doc_id: links[doc_id] for doc_id in documents})
        return 0
    if not documents:
        print(f"no documents in {library}")
        return 0
    rows = []
    for doc_id in documents:
        entry = links[doc_id]
        rows.append([doc_id, entry.get("status", "-"), entry.get("url") or "-", ", ".join(entry.get("versions") or []) or "-"])
        for candidate in entry.get("candidates") or []:
            rows.append(["", "candidate", candidate.get("url") or "-", ", ".join(candidate.get("versions") or []) or "-"])
    _table(rows, ["DOC_ID", "STATUS", "SITE_URL", "VERSIONS"])
    if pending:
        print(f"review {library / LINKS_FILE} and run `gwdocs site confirm` to accept the proposed links")
    return 0


def cmd_site_confirm(args) -> int:
    library = _library(args)
    links = read_links(library)
    if args.url is not None:
        if len(args.doc_ids) != 1:
            raise CommandError("--url takes exactly one DOC_ID")
        doc_id = args.doc_ids[0]
        document = _library_documents(library).get(doc_id)
        if document is None:
            raise CommandError(f"{doc_id}: not in the library")
        url, pdf = site_path(args.url), links.get(doc_id, {}).get("pdf") or document.get("source_file")
        if not url:
            raise CommandError(f"--url {args.url!r} names no document of the site")
        if not pdf:
            raise CommandError(f"{doc_id}: the library does not record the name of its PDF (source_file); set `pdf` in {LINKS_FILE}")
        links[doc_id] = confirmed_links({doc_id: {"status": CONFIRMED, "url": url, "pdf": pdf, "etags": {}}})[doc_id]
        write_links(library, links)
        print(f"{doc_id}: confirmed {url}")
        return 0
    for doc_id in args.doc_ids:
        status = links.get(doc_id, {}).get("status")
        if status not in (PROPOSED, CONFIRMED):
            raise CommandError(f"{doc_id}: its link is {status or 'missing'}, not proposed; pick the site document with `gwdocs site confirm {doc_id} --url <url>`")
    if args.doc_ids:
        names = args.doc_ids
    else:  # a proposal of a document no longer in the library is left as it is
        documents = _library_documents(library)
        names = [doc_id for doc_id in links if doc_id in documents]
    accepted = [doc_id for doc_id in dict.fromkeys(names) if links[doc_id].get("status") == PROPOSED]
    # A proposal that would not pass is refused, without printing a value that came from the file or the site.
    confirmed_links({doc_id: {**links[doc_id], "status": CONFIRMED} for doc_id in accepted}, show_values=False)
    for doc_id in accepted:
        links[doc_id] = {**links[doc_id], "status": CONFIRMED}
    if accepted:
        write_links(library, links)
    print(f"confirmed {len(accepted)} link(s)")
    return 0


def _site_note(session, text: str) -> None:
    print(session.scrub(text), flush=True)


def _site_error(session, doc_id: str, exc: SiteError) -> None:
    print(session.scrub(f"error: {doc_id}: {exc}"), file=sys.stderr, flush=True)


def _site_targets(session, doc_id: str, entry: dict, site_ids: dict[str, str]) -> tuple[list[tuple[str, str | None]], int]:
    """The linked URL and, when the site has one, the URL of the document's newer release with its label, and the
    failures: a failing version-selector request is reported and counted, and the linked URL is still a target."""
    targets: list[tuple[str, str | None]] = [(entry["url"], None)]
    site_id = site_ids.get(entry["url"])
    if site_id is None:
        _site_note(session, f"{doc_id}  {entry['url']}  not in the site catalogue: newer releases not checked")
        return targets, 0
    try:
        newer = newest_version(session.json(selectors_path(site_id)), entry["url"])
    except SiteError as exc:
        _site_error(session, doc_id, exc)
        return targets, 1
    if newer is not None:
        targets.append((newer[1], newer[0]))
    return targets, 0


def _download_target(folder: Path, name: str) -> Path:
    """A new subfolder of `folder` for one download and the PDF `name` in it; a name that would leave it is an error."""
    root = Path(folder).resolve()
    target = (root / str(len(list(root.iterdir()))) / name).resolve() if is_pdf_name(name) else None
    if target is None or target.parent.parent != root:
        raise SiteError(f"{name!r} is not a file name inside the download folder")
    target.parent.mkdir()
    return target


def _site_fetch(session, doc_id: str, entry: dict, site_ids: dict[str, str], folder: Path | None, downloads: list) -> int:
    """Check each target of one linked document and download what changed into `folder` (nothing on a dry run).

    A download is added to `downloads` as `(doc_id, url, etag, pdf)` once it is on disk, so a later target failing
    does not discard it; a failing target is reported and the next one still checked. Returns the failures.
    """
    etags = entry.get("etags") or {}
    targets, failures = _site_targets(session, doc_id, entry, site_ids)
    for url, label in targets:
        try:
            info = session.pdf_info(url, entry["pdf"])
            if info is None:
                if label is None:
                    raise SiteError(f"{url}: the site serves no {entry['pdf']}")
                _site_note(session, f"{doc_id}  {url}  release {label} has no {entry['pdf']}")
                continue
            if info.etag and etags.get(url) == info.etag:  # without a validator the PDF is downloaded and its SHA-256 decides
                _site_note(session, f"{doc_id}  {url}  unchanged")
                continue
            status = f"new release {label}" if label is not None and url not in etags else "changed"
            if folder is None:
                _site_note(session, f"{doc_id}  {url}  {status}  (dry run)")
                continue
            target = _download_target(folder, entry["pdf"])
            size = session.download(info, target)
            _site_note(session, f"{doc_id}  {url}  {status}  downloaded {size} bytes")
            downloads.append((doc_id, url, info.etag, target))
        except SiteError as exc:
            _site_error(session, doc_id, exc)
            failures += 1
    return failures


def _store_etags(library: Path, used: dict[str, dict], imported: list[tuple[str, str, str]]) -> None:
    """Store the ETag of each imported PDF in the links file as it is now, since it may have changed during the
    ingest: only into an entry whose `url` and `pdf` are still the ones the download used. A PDF imported without
    a validator drops the ETag stored for its URL, which described the PDF it replaced."""
    links = read_links(library)
    changed = False
    for doc_id, url, etag in imported:
        entry = links.get(doc_id)
        if entry is None or entry.get("url") != used[doc_id]["url"] or entry.get("pdf") != used[doc_id]["pdf"]:
            continue
        etags = dict(entry.get("etags")) if isinstance(entry.get("etags"), dict) else {}
        if etag:
            etags[url] = etag
        elif etags.pop(url, None) is None:
            continue
        entry["etags"] = etags
        changed = True
    if changed:
        write_links(library, links)


def cmd_site_update(args) -> int:
    library = _library(args)
    links = read_links(library)
    documents = _library_documents(library) if links else {}
    for doc_id, entry in sorted(links.items()):  # skipped before the checks, so a stale malformed link stops nothing
        if entry.get("status") == CONFIRMED and doc_id not in documents:
            print(f"{doc_id}  not in the library: skipped", flush=True)  # before the login: no URL, nothing to scrub it with
    linked = confirmed_links({doc_id: entry for doc_id, entry in links.items() if doc_id in documents})
    if not linked:
        raise CommandError("no confirmed links: run `gwdocs site link` and `gwdocs site confirm` first")
    product_map = read_product_map(library)  # a malformed map fails before logging in
    failures = 0
    with tempfile.TemporaryDirectory(prefix="gwdocs-site-", ignore_cleanup_errors=True) as scratch:
        folder = None if args.dry_run else Path(scratch)
        downloads: list[tuple[str, str, str, Path]] = []
        with open_site_session(args.browser) as session:
            site_ids = {doc.url: doc.id for doc in parse_catalogue(session.json(CATALOGUE_PATH))}
            for doc_id, entry in linked.items():
                try:
                    failures += _site_fetch(session, doc_id, entry, site_ids, folder, downloads)
                except SiteError as exc:  # one document the site does not serve must not stop the others
                    _site_error(session, doc_id, exc)
                    failures += 1
        if downloads:
            failed = set(_ingest_pdfs(library, [pdf for _, _, _, pdf in downloads], product_map))
            failures += len(failed)
            imported = [(doc_id, url, etag) for doc_id, url, etag, pdf in downloads if str(pdf) not in failed]
            if imported:
                _store_etags(library, linked, imported)
    if failures:
        print(f"{failures} failed", file=sys.stderr)
    return 1 if failures else 0


NO_PRODUCTS = "name the products to follow with --product, for example --product PolicyCenter"


def _discover_options(args, library: Path) -> dict:
    """The products and release to follow: those given on the command line replace the remembered ones and are stored."""
    remembered = read_discover(library)
    options = {
        "products": normalize_products(args.product) if args.product else remembered["products"],
        "release": args.release.strip() if args.release is not None else remembered["release"],
    }
    if not normalize_products(options["products"]):  # blank or punctuation-only names follow nothing
        raise CommandError(NO_PRODUCTS)
    if options != remembered:
        write_discover(library, options)
    return options


def _known_urls(links: dict[str, dict]) -> set[str]:
    """The site URLs the links already cover: the `url` of each link and the URLs its ETags were stored for."""
    known = set()
    for entry in links.values():
        if isinstance(entry.get("url"), str):
            known.add(entry["url"])
        if isinstance(entry.get("etags"), dict):
            known.update(url for url in entry["etags"] if isinstance(url, str))
    return known


def _no_pdf_reason(build) -> str:
    if build is None:
        return "no build record"
    kind = build.get("type") if isinstance(build, dict) else None
    return str(kind) if kind else "no build type"


def _discover_probe(session, doc) -> tuple[str | None, object, str]:
    """The PDF name and `PdfInfo` of a discovered document, or None and why it has no PDF."""
    build = session.json_or_none(build_path(doc.id))
    name = pdf_name(build)
    if name is not None and not is_pdf_name(name):
        raise SiteError(f"the build record names {name!r}, not a single PDF file name")
    info = session.pdf_info(doc.url, name) if name is not None else None
    return (name, info, "") if info is not None else (None, None, _no_pdf_reason(build))


def _scrubbed(session, value):
    if isinstance(value, str):
        return session.scrub(value)
    if isinstance(value, list):
        return [_scrubbed(session, item) for item in value]
    if isinstance(value, dict):
        return {key: _scrubbed(session, item) for key, item in value.items()}
    return value


def _print_discovered(session, found: list, as_json: bool) -> None:
    if as_json:
        rows = [
            {
                "site_id": doc.id,
                "url": doc.url,
                "title": doc.title,
                "versions": list(doc.versions),
                "products": list(doc.products),
                "releases": list(doc.releases),
                "pdf": name,
                "no_pdf": reason or None,
            }
            for doc, name, _, reason in found
        ]
        _print_json(_scrubbed(session, rows))
        return
    for doc, name, _, reason in found:
        _site_note(session, f"{doc.url}  {', '.join(doc.versions) or '-'}  {doc.title or '-'}  {name or f'no PDF ({reason})'}")


def _record_discovered(library: Path, doc_id: str, url: str, pdf: str, etag: str) -> str:
    """Link an imported site document to the library document it produced, in the links file as it is now: a
    document without a link gets a confirmed one; a linked document keeps its `url` and only gains the URL in its
    `etags`. The URL is stored with an empty ETag when the site sent none, so `site discover` knows it and
    `site update` still downloads it (an empty ETag never matches)."""
    links = read_links(library)
    entry = links.get(doc_id)
    if entry is None:
        links[doc_id] = confirmed_links({doc_id: {"status": CONFIRMED, "url": url, "pdf": pdf, "etags": {url: etag}}})[doc_id]
        write_links(library, links)
        return f"{url}  linked to {doc_id}"
    where = f"{LINKS_FILE}: the {'confirmed ' if entry.get('status') == CONFIRMED else ''}link of {doc_id}"
    etags = check_etags(where, entry.get("etags", {}), show_values=False)
    links[doc_id] = {**entry, "etags": {**etags, url: etag}}
    write_links(library, links)
    return f"{url}  ETag recorded in the link of {doc_id}" if etag else f"{url}  recorded in the link of {doc_id} without an ETag"


def _holds_pdf(library: Path, sha256: str) -> bool:
    """Whether a library version was built from the PDF with this SHA-256, by any pipeline version."""
    for version_dir in scan_library(library):
        try:
            if read_manifest(version_dir).get("source_sha256") == sha256:
                return True
        except (OSError, ValueError):
            continue
    return False


def _import_discovered(session, library: Path, downloads: list) -> int:
    """Ingest each downloaded PDF like `gwdocs ingest` and link it right away. A document the library does not hold
    (no version and no entry in products.json, by the doc_id its cover gives) is ingested with its catalogue products
    like `gwdocs ingest --product`; any other without products, and nothing about its tags is written. Returns the
    failures."""
    failures = 0
    for doc, name, etag, target in downloads:
        try:
            cover_doc_id = pdf_doc_id(target)
        except Exception as exc:  # one unreadable PDF must not stop the others
            print(session.scrub(f"error: {doc.url}: cannot read the cover of {name}: {type(exc).__name__}: {exc}"), file=sys.stderr, flush=True)
            failures += 1
            continue
        product_map = read_product_map(library)
        # New means no version of that doc_id and no version built from these bytes: a PDF the library holds under
        # another doc_id (a cover without a name is named after its file) must keep that document's tags.
        new = cover_doc_id not in product_map and not _doc_versions(library, cover_doc_id) and not _holds_pdf(library, _sha256(target))
        products = (normalize_products(doc.products) or None) if new else None
        if _ingest_pdfs(library, [target], product_map, products=products):
            print(session.scrub(f"error: {doc.url}: the ingest failed"), file=sys.stderr, flush=True)
            failures += 1
            continue
        version_dir = _ingested_version(library, _sha256(target), None, pipeline_version())
        if version_dir is None:
            print(session.scrub(f"error: {doc.url}: the imported version is not in the library"), file=sys.stderr, flush=True)
            failures += 1
            continue
        try:
            _site_note(session, _record_discovered(library, read_manifest(version_dir)["doc_id"], doc.url, name, etag))
        except (ValueError, OSError) as exc:  # a link that cannot be recorded must not stop the others
            print(session.scrub(f"error: {doc.url}: {exc}"), file=sys.stderr, flush=True)
            failures += 1
    return failures


def cmd_site_discover(args) -> int:
    library = _library(args)
    known = _known_urls(read_links(library))
    options = _discover_options(args, library)
    if args.do_import:
        read_product_map(library)  # a malformed map fails before logging in
    failures = 0
    with ExitStack() as stack:
        scratch = stack.enter_context(tempfile.TemporaryDirectory(prefix="gwdocs-site-", ignore_cleanup_errors=True))
        downloads: list = []
        with open_site_session(args.browser) as session:
            docs = parse_catalogue(session.json(CATALOGUE_PATH))
            found = []
            for doc in discoverable(docs, options["products"], options["release"] or newest_release(docs), known):
                if not is_site_path(doc.url):
                    print(session.scrub(f"error: {doc.url!r}: the catalogue URL is not a relative site path"), file=sys.stderr, flush=True)
                    failures += 1
                    continue
                try:
                    found.append((doc, *_discover_probe(session, doc)))
                except SiteError as exc:  # one document the site does not answer for must not stop the others
                    _site_error(session, doc.url, exc)
                    failures += 1
            _print_discovered(session, found, args.json)
            if args.json:  # stdout holds the JSON list only: what the import reports goes to stderr
                stack.enter_context(redirect_stdout(sys.stderr))
            if args.do_import:
                for doc, name, info, _ in [item for item in found if item[2] is not None][: args.limit]:
                    try:
                        if _carries_credentials(session, {"url": doc.url, "pdf": name, "etag": info.etag, "products": list(doc.products)}):
                            raise SiteError("its site URL, PDF name, ETag or product names carry the credentials; not imported")
                        target = _download_target(Path(scratch), name)
                        size = session.download(info, target)
                    except SiteError as exc:
                        _site_error(session, doc.url, exc)
                        failures += 1
                        continue
                    _site_note(session, f"{doc.url}  downloaded {size} bytes")
                    downloads.append((doc, name, info.etag, target))
        failures += _import_discovered(session, library, downloads)
    if failures:
        print(f"{failures} failed", file=sys.stderr)
    return 1 if failures else 0


# --- parser --------------------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    # Global options are accepted before or after the command; SUPPRESS keeps the subcommand copy from
    # overwriting a value given before it.
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--library", metavar="DIR", default=argparse.SUPPRESS, help="library directory (overrides GWDOCS_HOME)")
    common.add_argument("-v", "--verbose", action="store_true", default=argparse.SUPPRESS, help="verbose logging to stderr")

    parser = argparse.ArgumentParser(prog="gwdocs", description="Local Guidewire documentation knowledge base.")
    parser.add_argument("--library", metavar="DIR", default=None, help="library directory (overrides GWDOCS_HOME)")
    parser.add_argument("-v", "--verbose", action="store_true", default=False, help="verbose logging to stderr")
    sub = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    def command(name, func, help_text):
        p = sub.add_parser(name, parents=[common], help=help_text, description=help_text)
        p.set_defaults(func=func)
        return p

    p = command("ingest", cmd_ingest, "Convert PDFs into the library and index them.")
    p.add_argument("paths", nargs="+", metavar="PATH", help="PDF files or folders of PDFs")
    p.add_argument("--product", action="append", metavar="P", help="tag the versions with a product (repeatable)")
    p.add_argument("--force", action="store_true", help="convert and index again even if unchanged")
    p.add_argument("--no-index", action="store_true", help="only convert; do not update the index")
    p.add_argument("--recursive", action="store_true", help="also look for PDFs in subfolders")
    p.add_argument("--pages", type=_pages, metavar="N,N", help="debugging: convert only these 1-based pages, e.g. 55,37")

    p = command("sync", cmd_sync, "Make the index match the library (index new/changed, drop removed).")
    p.add_argument("--force", action="store_true", help="re-index every version")
    p.add_argument("--json", action="store_true", help="print the report as JSON")

    p = command("reindex", cmd_reindex, "Re-index every library version, or rebuild vectors only.")
    p.add_argument("--rebuild-vectors", action="store_true", help="recompute all vectors (after an embedding model change)")
    p.add_argument("--json", action="store_true", help="print the report as JSON")

    p = command("list", cmd_list, "List indexed document versions.")
    p.add_argument("--json", action="store_true", help="print JSON")

    p = command("search", cmd_search, "Hybrid search over the indexed documentation.")
    p.add_argument("query", help="search text")
    p.add_argument("--doc", metavar="ID", help="only this doc_id")
    p.add_argument("--release", metavar="R", help="only this release, e.g. 2024.11")
    p.add_argument("--product", metavar="P", help="only versions tagged with this product")
    p.add_argument("--all-versions", action="store_true", help="include superseded versions")
    p.add_argument("--limit", type=_limit, default=8, metavar="N", help="number of results, 1 or more (default 8)")
    p.add_argument("--json", action="store_true", help="print JSON with full chunk texts")

    p = command("section", cmd_section, "Print a section as markdown.")
    p.add_argument("section_id")
    p.add_argument("--no-subsections", action="store_true", help="omit nested subsections")

    p = command("page", cmd_page, "Print one page of a document version as markdown.")
    p.add_argument("version_key", metavar="VERSION_KEY", help="<doc_id>/<version_id>")
    p.add_argument("page", type=int)

    p = command("check", cmd_check, "Print the extraction quality report of a version.")
    p.add_argument("target", metavar="VERSION_KEY_OR_DIR", help="<doc_id>/<version_id> or a version directory")
    p.add_argument("--json", action="store_true", help="print JSON")

    p = command("products", cmd_products, "Set the product tags of a version.")
    p.add_argument("version_key", metavar="VERSION_KEY", help="<doc_id>/<version_id>")
    p.add_argument("--set", nargs="+", required=True, metavar="P", help="products, e.g. PolicyCenter IntegrationGateway")

    p = command("remove", cmd_remove, "Remove a version from the index, optionally deleting its files.")
    p.add_argument("version_key", metavar="VERSION_KEY", help="<doc_id>/<version_id>")
    p.add_argument("--delete-files", action="store_true", help="also delete the version directory")
    p.add_argument("--yes", action="store_true", help="confirm deleting files")

    command("stale", cmd_stale, "List versions ingested by an older pipeline version.")

    p = command("reingest-stale", cmd_reingest_stale, "Re-ingest stale versions from their source.pdf.")
    p.add_argument("--yes", action="store_true", help="re-ingest (without it, only show the plan)")

    rules_help = (
        "Cloud Assurance rules and Guidewire Studio inspections: import a Cloud Assurances plugin release or a Guidewire "
        "Studio directory, list the imported rulesets, check source files and validate entity and typelist metadata "
        "and PCF files."
    )
    p = sub.add_parser("rules", parents=[common], help=rules_help, description=rules_help)
    rules = p.add_subparsers(dest="rules_command", required=True, metavar="ACTION")

    def rules_command(name, func, help_text):
        q = rules.add_parser(name, parents=[common], help=help_text, description=help_text)
        q.set_defaults(func=func)
        return q

    q = rules_command(
        "import",
        cmd_rules_import,
        "Import a Cloud Assurances plugin zip as the current ruleset of its language (the Java-only plugin as the "
        "java ruleset; the InsuranceSuite Cloud Assurances plugin zip, whose jar is "
        "cloud-assurances-plugin-<studio version>-<version>.jar, as the insurancesuite ruleset of its plugin version, "
        "a catalog that rules check does not use), or a Guidewire Studio directory "
        "(the application directory, its studio/ or studio/plugins/ directory) as the current studio ruleset. "
        "The application directory also stores its PCF schema (modules/pcf.xsd) under the product of "
        "modules/configuration/product.properties, one per application. Re-importing a version or a product replaces it.",
    )
    q.add_argument(
        "source",
        metavar="ZIP_OR_DIR",
        help="the plugin zip, e.g. CloudAssurancesPlugin-Java-<version>.zip or "
        "CloudAssurancesPlugin-<studio version>-<version>.zip, or the Guidewire Studio directory, e.g. C:/gw/<app>",
    )
    q = rules_command(
        "list",
        cmd_rules_list,
        "List imported rulesets (java from the Cloud Assurances plugin, insurancesuite from the InsuranceSuite "
        "Cloud Assurances plugin, studio from Guidewire Studio); "
        "the last imported one of each language is current. The PCF schemas imported per product follow the table.",
    )
    q.add_argument("--json", action="store_true", help="print JSON")
    q = rules_command(
        "check",
        cmd_rules_check,
        "Check a Java or Gosu file against the current Java plugin ruleset (a text check of imports and qualified names, "
        "not the plugin's type analysis); Gosu files are also checked against the Guidewire Studio inspections of the "
        "current studio ruleset (text patterns without type information), and either ruleset is enough for them. "
        "Exits 1 when there are findings.",
    )
    q.add_argument("file", metavar="FILE", help="the source file")
    q.add_argument("--language", choices=SOURCE_LANGUAGES, help="source language (default: from the extension: .java, .gs/.gsx/.gst)")
    q.add_argument("--product", metavar="P", help="the product the code is for, e.g. IntegrationGateway (rules for other products are skipped)")
    q.add_argument(
        "--no-style",
        dest="style",
        action="store_false",
        help="leave out the Guidewire Studio style checks (XT-009 redundant semicolon, XT-005 line length, XT-019 private field name), which are on by default",
    )
    q.add_argument("--json", action="store_true", help="print JSON")
    q = rules_command(
        "validate",
        cmd_rules_validate,
        "Validate an entity (.eti, .etx, .eto) or typelist (.tti, .ttx, .tix) metadata file against the metadata schema "
        "of the current studio ruleset (datamodel.xsd or typelists.xsd), or a PCF file (.pcf) against the pcf.xsd "
        "imported with its application. It checks the structure only, not whether the entities, typelists or columns "
        "it references exist, nor PCF widget ids, referenced PCF files, entities or Gosu expressions inside attributes. "
        "Exits 1 when the file is not valid.",
    )
    q.add_argument("file", metavar="FILE", help="the metadata or PCF file")
    q.add_argument("--kind", choices=METADATA_KINDS, help="metadata kind (default: from the extension)")
    q.add_argument(
        "--product",
        metavar="P",
        help="for a PCF file, the product whose PCF schema to use, e.g. ClaimCenter (default: the only product imported); ignored for entity and typelist files",
    )
    q.add_argument("--json", action="store_true", help="print JSON")

    site_help = (
        "Update the library from the Guidewire documentation site (https://docs.guidewire.com): link each library "
        "document to its site document once, confirm the links, then download and ingest the PDFs that changed and the "
        "newest release of each linked document; discover the site documents of the followed products that the library "
        "does not hold and import their PDFs. Logs in with GWDOCS_SITE_USER and GWDOCS_SITE_PASSWORD through an "
        "installed Edge or Chrome; needs the `site` extra."
    )
    p = sub.add_parser("site", parents=[common], help=site_help, description=site_help)
    site = p.add_subparsers(dest="site_command", required=True, metavar="ACTION")

    def site_command(name, func, help_text):
        q = site.add_parser(name, parents=[common], help=help_text, description=help_text)
        q.set_defaults(func=func)
        return q

    browser_help = "installed browser to log in with (default msedge)"
    q = site_command(
        "link",
        cmd_site_link,
        f"Propose the site document of every library document whose link is not confirmed (same title words, a PDF named "
        f"like the library's, then the release and the publication date) and store the proposals in {LINKS_FILE} in the "
        "library; then list every link. A proposal whose site URL carries the credentials is stored as unmatched. Opens "
        "no session when every link is confirmed.",
    )
    q.add_argument("--browser", choices=BROWSERS, default=BROWSERS[0], help=browser_help)
    q.add_argument("--json", action="store_true", help="print the links as JSON")
    q = site_command(
        "confirm",
        cmd_site_confirm,
        "Confirm the proposed links (those of every document in the library, or of the named documents), so `site "
        "update` updates them; with --url, set the link of one library document to that site document (a relative "
        "site path once the site address, followed by /, ? or #, is removed). A proposal whose url or pdf breaks the "
        "rules of a confirmed link is refused and nothing is confirmed. Does not use the network.",
    )
    q.add_argument("doc_ids", nargs="*", metavar="DOC_ID", help="library documents (default: every proposed link of a document in the library)")
    q.add_argument("--url", metavar="URL", help="the site document of the one DOC_ID, e.g. https://docs.guidewire.com/cloud/is/202607/configpc")
    q = site_command(
        "update",
        cmd_site_update,
        "For each confirmed link of a document in the library, download the PDF when the site published it again (its "
        "ETag changed) and the PDF of the document's newest release, and ingest them like `gwdocs ingest` (new releases "
        "can take hours to convert). Links of documents no longer in the library are skipped and the others checked "
        "before logging in; redirects are not followed. Exits 1 when a PDF or a version selector failed; the PDFs already "
        "downloaded and the other documents still update, and the linked PDF is still checked when its version selector fails.",
    )
    q.add_argument("--dry-run", action="store_true", help="only report what changed; download and ingest nothing")
    q.add_argument("--browser", choices=BROWSERS, default=BROWSERS[0], help=browser_help)
    q = site_command(
        "discover",
        cmd_site_discover,
        f"List the English site documents of the followed products, of the followed release or of no release, that no "
        f"link in {LINKS_FILE} names (neither as its url nor in its etags); paths under self-managed/, portal/ and l10n/ "
        "are left out. The products and the release given are remembered in the links file and used when none are given; "
        "the default release is the newest one of the site. Each line gives the URL, the versions, the title and the PDF "
        "name, or no PDF with the build type; the catalogue rows of one URL are one document. Products that are blank or "
        "only punctuation count as none. With --import, download the PDFs and ingest them like `gwdocs ingest`: a "
        "document the library does not hold yet (no version and no entry in products.json, by the doc_id its cover "
        "gives) with the products of its catalogue entry, like `ingest --product`, any other without products, so its "
        "tags stay as they are. Record a confirmed link for each right away (a document already linked only gains the "
        "new URL in its etags, with an empty ETag when the site sent none); documents without a PDF are only listed. "
        "Redirects are not followed. Exits 1 when a document failed; the others still go on.",
    )
    q.add_argument("--product", action="append", metavar="P", help="a product to follow (repeatable), e.g. PolicyCenter; replaces the remembered products")
    q.add_argument("--release", metavar="R", help="the release to follow, e.g. Revelstoke; replaces the remembered one (an empty value follows the newest)")
    q.add_argument("--import", dest="do_import", action="store_true", help="download and ingest the PDFs listed and link them")
    q.add_argument("--limit", type=_limit, metavar="N", help="with --import, import at most N documents (default all)")
    q.add_argument("--browser", choices=BROWSERS, default=BROWSERS[0], help=browser_help)
    q.add_argument("--json", action="store_true", help="print the list as JSON")
    return parser


def _utf8_console() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError, OSError):
            pass


def main(argv: list[str] | None = None) -> int:
    _utf8_console()
    args = build_parser().parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.WARNING, stream=sys.stderr, format="%(levelname)s %(name)s: %(message)s")
    try:
        return args.func(args)
    except (CommandError, SiteError, KeyError, ValueError, OSError, SearchIndexError, sqlite3.Error) as exc:
        message = exc.args[0] if isinstance(exc, KeyError) and exc.args else exc
        print(f"error: {message}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
