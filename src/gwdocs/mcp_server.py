"""MCP server (stdio) exposing the indexed Guidewire documentation to coding agents.

Run with `gwdocs-mcp` or `python -m gwdocs.mcp_server`. stdout is the protocol channel: logging goes to
stderr, and while serving the SDK points fd 1 at stderr so stray prints cannot corrupt the stream.
Startup stays light (no Docling, no torch); the embedding model loads on the first search, or earlier
in a background thread unless `GWDOCS_MCP_WARMUP=0`, and then stays warm.
"""
import os

# Before anything can import transformers/sentence-transformers: no progress bars or chatter.
for _key, _value in {
    "TRANSFORMERS_VERBOSITY": "error",
    "HF_HUB_DISABLE_PROGRESS_BARS": "1",
    "TOKENIZERS_PARALLELISM": "false",
    "TQDM_DISABLE": "1",
}.items():
    os.environ.setdefault(_key, _value)

import json  # noqa: E402
import logging  # noqa: E402
import re  # noqa: E402
import sqlite3  # noqa: E402
import sys  # noqa: E402
import threading  # noqa: E402
from collections.abc import Callable, Iterator  # noqa: E402
from contextlib import asynccontextmanager, closing, contextmanager  # noqa: E402
from pathlib import Path  # noqa: E402
from typing import Annotated, Literal  # noqa: E402

from mcp.server.mcpserver import Image, MCPServer  # noqa: E402
from mcp.server.mcpserver.exceptions import ToolError  # noqa: E402
from mcp_types import TextContent, ToolAnnotations  # noqa: E402
from pydantic import Field  # noqa: E402

from gwdocs.config import index_path, library_dir  # noqa: E402
from gwdocs.index import SearchIndexError, get_page, get_section, list_documents, resolve_image, search  # noqa: E402
from gwdocs.index.embed import Embedder  # noqa: E402
from gwdocs.index.schema import SCHEMA_VERSION, check_format, connect, get_meta  # noqa: E402
from gwdocs.index.store import section_id as make_section_id  # noqa: E402
from gwdocs.registry import normalize_products  # noqa: E402
from gwdocs.rules import (  # noqa: E402
    INSURANCESUITE,
    INSURANCESUITE_LANGUAGES,
    METADATA_SCHEMAS,
    PCF,
    SOURCE_LANGUAGES,
    STUDIO_LIMITS,
    STUDIO_SOURCE_LANGUAGES,
    MissingSchemaError,
    RulesError,
    check_all,
    current_ruleset,
    insurancesuite_summary,
    lookup_gosu_error,
    lookup_internal_api,
    pcf_schema,
    rules_summary,
    ruleset_language,
    studio_schemas_dir,
    studio_summary,
    validate_metadata,
)

log = logging.getLogger(__name__)

SERVER_NAME = "gwdocs"
HIT_TEXT_CHARS = 1200
DEFAULT_LIMIT = 8
MAX_LIMIT = 20
GOSU_ERROR_LIMIT, MAX_GOSU_ERROR_LIMIT = 10, 50
DEFAULT_SECTION_CHARS = 20000
MIN_SECTION_CHARS, MAX_SECTION_CHARS = 500, 100_000
MAX_TOC_DEPTH = 10
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".webp"}
FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")

INSTRUCTIONS = """\
gwdocs searches licensed Guidewire product documentation indexed locally from the official PDFs \
(InsuranceSuite: PolicyCenter, BillingCenter, ClaimCenter; Integration Gateway; App Events; and other \
ingested guides). Workflow: call search_docs first, then read the full section with get_section (or \
get_page / get_toc) before answering; do not answer from snippets alone. Cite the document name, release \
and page(s) of what you use. Narrow with `product` (or `doc_id`), not `release`: most documents declare \
'Latest' or a different release string, or none, so a `release` filter silently hides most of the \
library. Searches already target the current (last imported) version of each document; use `release` \
only together with `doc_id` and include_superseded=true to compare versions of one document. \
Before writing Guidewire Java or Gosu code (xCenters or Integration Gateway), call list_assurance_rules \
(language 'xml', 'json' or 'yaml' lists the InsuranceSuite Cloud Assurance rules of those files, which are not checked); \
before writing Gosu, also call get_gosu_conventions once and follow its Guidewire Studio code style, live \
templates and file templates. After writing the code, call check_code and fix its findings (lookup_internal_api \
gives replacements for internal APIs) before presenting it. check_code is a text check of imports and qualified \
names, not the Cloud Assurances plugin itself; on Gosu it also reports Guidewire Studio inspection ids (XT-...) \
from text patterns without type information; pass style=false to check_code to leave out its three Studio style \
checks when checking existing code where only defects matter, and keep them on for code you generate. To \
interpret a Gosu compile error from Studio or the build, call lookup_gosu_error with its message or key. Before \
presenting generated entity or typelist metadata (.eti, .etx, .tti, .ttx) or PCF files (.pcf: kind='pcf' with the \
product), call validate_metadata and fix its errors; it checks the structure against the Guidewire Studio schema, \
not references to other entities or typelists, nor PCF widget ids, referenced PCF files, entities or Gosu inside \
attributes.\
"""

MISSING_INDEX = (
    "The Guidewire documentation index does not exist yet ({path}). Ask the user to build it with "
    "`gwdocs ingest <pdf or folder>` (or `gwdocs sync` if the library is already converted)."
)


MISSING_RULESET = (
    "No Cloud Assurance ruleset has been imported into {library}. Ask the user to import the Cloud Assurances plugin "
    "with `gwdocs rules import <zip>`."
)

MISSING_GOSU_RULESET = (
    "No Cloud Assurance or Guidewire Studio ruleset has been imported into {library}. Ask the user to import the Cloud "
    "Assurances plugin with `gwdocs rules import <zip>` or the Guidewire Studio inspections with "
    "`gwdocs rules import <application directory>`."
)

MISSING_INSURANCESUITE_RULESET = (
    "No InsuranceSuite Cloud Assurance ruleset has been imported into {library}. Ask the user to import the "
    "InsuranceSuite Cloud Assurances plugin with `gwdocs rules import <zip>`."
)

RULE_LIST_LANGUAGES = (*SOURCE_LANGUAGES, *INSURANCESUITE_LANGUAGES)

MISSING_STUDIO_RULESET = (
    "No Guidewire Studio ruleset has been imported into {library}. Ask the user to import the Guidewire Studio "
    "inspections and conventions of an InsuranceSuite application with `gwdocs rules import <application directory>`."
)

OLD_STUDIO_RULESET = (
    "The Guidewire Studio ruleset {version} in {library} was imported before the Gosu compiler messages were added. Ask "
    "the user to import the application directory again with `gwdocs rules import <application directory>`."
)


MISSING_SCHEMAS = (
    "The Guidewire Studio ruleset {version} in {library} has no metadata schemas. Ask the user to import the application "
    "directory again with `gwdocs rules import <application directory>`."
)

MISSING_SCHEMA_FILE = "{error}. Ask the user to import the application directory again with `gwdocs rules import <application directory>`."

MISSING_PCF_SCHEMA = (
    "No PCF schema has been imported into {library}. Ask the user to import the InsuranceSuite application directory the "
    "PCF files belong to with `gwdocs rules import <application directory>` (each application has its own PCF schema)."
)


def make_embedder() -> Embedder:
    """The embedder used for search queries; tests pass their own factory to `build_server`."""
    from gwdocs.index.embed import SentenceTransformerEmbedder

    return SentenceTransformerEmbedder()


def _json(data: dict) -> TextContent:
    return TextContent(type="text", text=json.dumps(data, ensure_ascii=False, separators=(",", ":"), default=str))


def _pages(start: int, end: int) -> str:
    return str(start) if start == end else f"{start}-{end}"


def _truncate(text: str, limit: int = HIT_TEXT_CHARS) -> tuple[str, bool]:
    if len(text) <= limit:
        return text, False
    cut = text.rfind(" ", 0, limit)
    return text[: cut if cut > limit * 0.8 else limit].rstrip() + "...", True


def block_boundaries(markdown: str) -> list[int]:
    """Offsets just after each blank line outside fenced code: places where a slice can end cleanly.

    Tables and paragraphs never contain blank lines, so these offsets never fall inside them either.
    """
    boundaries, fence, pos = [], None, 0
    for line in markdown.split("\n"):
        pos += len(line) + 1
        match = FENCE.match(line)
        if fence is None:
            if match:
                fence = match.group(1)
            elif not line.strip():
                boundaries.append(min(pos, len(markdown)))
        elif (closing := line.strip()) and set(closing) == {fence[0]} and len(closing) >= len(fence):
            fence = None
    return boundaries


def slice_markdown(markdown: str, offset: int, max_chars: int) -> tuple[str, int | None]:
    """`markdown[offset:end]` ending on a block boundary, plus the next offset (None at the end).

    A single block longer than the budget is returned whole when it fits in twice the budget; beyond
    that it is cut at the last line break, else the last space (else hard) so a reply stays bounded.
    """
    if offset >= len(markdown) or offset + max_chars >= len(markdown):
        return markdown[offset:], None
    limit = offset + max_chars
    boundaries = [b for b in block_boundaries(markdown) if b > offset]
    fitting = [b for b in boundaries if b <= limit]
    if fitting:
        end = fitting[-1]
    elif boundaries and boundaries[0] <= offset + 2 * max_chars:
        end = boundaries[0]
    else:
        window = markdown[offset:limit]
        cut = window.rfind("\n")
        if cut <= 0:
            cut = window.rfind(" ")
        end = offset + cut + 1 if cut > 0 else limit
    return markdown[offset:end], (end if end < len(markdown) else None)


class DocsService:
    """The tools' logic over one index file: a SQLite connection per call, one shared warm embedder."""

    def __init__(self, index_file: Path | str, embedder_factory: Callable[[], Embedder] | None = None):
        self.index_file = Path(index_file)
        self._embedder_factory = embedder_factory or make_embedder
        self._embedder: Embedder | None = None
        # Guards loading the model and every query embedding (one model shared by worker threads).
        self._embed_lock = threading.Lock()

    # --- plumbing ----------------------------------------------------------------------------------

    def _ready_embedder(self) -> Embedder:
        """Call with `_embed_lock` held: the embedder, created and loaded (first query embedded) once."""
        if self._embedder is None:
            embedder = self._embedder_factory()
            embedder.embed_query("warm up")  # loads the model weights now rather than mid-search
            self._embedder = embedder
        return self._embedder

    def warm_up(self) -> None:
        if not self.index_file.is_file():
            return
        try:
            with self._embed_lock:
                self._ready_embedder()
        except Exception:  # a failed warm-up is retried (and reported) by the first search
            log.warning("embedding model warm-up failed", exc_info=True)

    @contextmanager
    def _read(self) -> Iterator[sqlite3.Connection]:
        """A connection for one tool call; index problems become tool errors with a remedy."""
        missing = ToolError(MISSING_INDEX.format(path=self.index_file))
        if not self.index_file.is_file():
            raise missing
        try:
            with closing(connect(self.index_file)) as conn:
                try:
                    version = get_meta(conn, "schema_version")
                except sqlite3.OperationalError:  # file exists but no schema yet
                    raise missing from None
                if version is None:
                    raise missing
                if int(version) != SCHEMA_VERSION:
                    raise ToolError(
                        f"index schema v{version} != expected v{SCHEMA_VERSION}; ask the user to run `gwdocs reindex`"
                    )
                check_format(conn)  # an older-format index asks for `gwdocs reindex` instead of mixing formats
                yield conn
        except (SearchIndexError, sqlite3.Error) as exc:
            raise ToolError(f"cannot read the documentation index: {exc}") from exc

    @staticmethod
    def _document(conn: sqlite3.Connection, version_key: str) -> sqlite3.Row:
        row = conn.execute(
            "SELECT version_key, doc_id, document_name, release, manifest FROM documents WHERE version_key = ?",
            (version_key,),
        ).fetchone()
        if row is None:
            raise ToolError(f"unknown document version {version_key!r}; call list_documents for valid version_key values")
        return row

    # --- tools -------------------------------------------------------------------------------------

    def search_docs(self, query: str, product: str | None = None, release: str | None = None, doc_id: str | None = None,
                    include_superseded: bool = False, limit: int = DEFAULT_LIMIT) -> dict:
        if not query or not query.strip():
            raise ToolError("query must not be empty")
        products = normalize_products([product]) if product else []
        limit = max(1, min(int(limit), MAX_LIMIT))
        with self._read() as conn, self._embed_lock:
            embedder = self._ready_embedder()
            hits = search(conn, query, embedder, doc_id=doc_id or None, release=release or None,
                          product=products[0] if products else None, include_superseded=include_superseded, limit=limit)
        results = []
        for rank, hit in enumerate(hits, start=1):
            text, truncated = _truncate(hit.text)
            results.append({
                "rank": rank, "score": round(hit.score, 4), "document_name": hit.document_name,
                "doc_id": hit.version_key.split("/", 1)[0], "release": hit.release, "version_key": hit.version_key,
                "section_id": hit.section_id, "section_path": " > ".join(hit.section_path),
                "pages": _pages(hit.page_start, hit.page_end), "text": text, "truncated": truncated,
            })
        data: dict = {"hits": results}
        if not results:
            data["hint"] = ("no results; try other wording or an exact identifier, drop filters, "
                            "or set include_superseded=true")
        return data

    def get_section(self, section_id: str, include_subsections: bool = False, offset: int = 0,
                    max_chars: int = DEFAULT_SECTION_CHARS) -> dict:
        max_chars = max(MIN_SECTION_CHARS, min(int(max_chars), MAX_SECTION_CHARS))
        with self._read() as conn:
            try:
                section = get_section(conn, section_id, include_subsections=include_subsections)
            except KeyError:
                raise ToolError(f"unknown section_id {section_id!r}; get section ids from search_docs or get_toc") from None
        markdown = section["markdown"]
        if offset < 0 or (offset and offset >= len(markdown)):
            raise ToolError(f"offset {offset} is outside the section markdown (0..{max(len(markdown) - 1, 0)})")
        text, next_offset = slice_markdown(markdown, offset, max_chars)
        return {
            "section_id": section["section_id"], "title": section["title"], "path": " > ".join(section["path"]),
            "document_name": section["document_name"], "doc_id": section["doc_id"], "release": section["release"],
            "version_key": section["version_key"], "pages": _pages(section["page_start"], section["page_end"]),
            "parent_section_id": section["parent"]["section_id"] if section["parent"] else None,
            "children": [{"section_id": c["section_id"], "title": c["title"]} for c in section["children"]],
            "include_subsections": include_subsections, "offset": offset, "total_chars": len(markdown),
            "next_offset": next_offset, "markdown": text,
        }

    def get_page(self, version_key: str, page: int) -> dict:
        with self._read() as conn:
            doc = self._document(conn, version_key)
            page_count = json.loads(doc["manifest"]).get("page_count")
            if page < 1 or (page_count and page > page_count):
                raise ToolError(f"page {page} is out of range 1..{page_count or '?'} for {version_key}")
            result = get_page(conn, version_key, page)
        data = {
            "version_key": version_key, "document_name": result["document_name"], "release": doc["release"],
            "page": page, "page_count": page_count,
            "sections": [{"section_id": s["section_id"], "path": " > ".join(s["path"])} for s in result["sections"]],
            "markdown": result["markdown"],
        }
        if not result["markdown"]:
            data["hint"] = "no extracted content on this page (blank page or not converted)"
        return data

    def list_documents(self) -> dict:
        with self._read() as conn:
            docs = list_documents(conn)
        data: dict = {"documents": [
            {key: d[key] for key in ("version_key", "doc_id", "document_name", "status", "release", "revision",
                                     "products", "page_count", "chunks")}
            for d in docs
        ]}
        if not docs:
            data["hint"] = "the index is empty; ask the user to run `gwdocs ingest <pdf or folder>`"
        return data

    def get_image(self, version_key: str, image_path: str) -> Image:
        if Path(image_path).suffix.lower() not in IMAGE_SUFFIXES:
            raise ToolError(f"not an image path: {image_path!r} (expected e.g. images/p13_1.png)")
        with self._read() as conn:
            self._document(conn, version_key)
            try:
                path = resolve_image(conn, version_key, image_path)
            except (ValueError, FileNotFoundError) as exc:
                raise ToolError(str(exc)) from None
        return Image(path=path)

    def get_toc(self, version_key: str, max_depth: int = 3) -> dict:
        max_depth = max(1, min(int(max_depth), MAX_TOC_DEPTH))
        with self._read() as conn:
            doc = self._document(conn, version_key)
            indexed = {row[0]: row for row in conn.execute(
                "SELECT section_id, path, title, page_start FROM sections WHERE version_key = ? ORDER BY ord", (version_key,))}
        toc = json.loads(doc["manifest"]).get("toc") or []
        if toc:
            entries = [(tuple(e["path"]), e["title"], e["page"]) for e in toc]
            source = "pdf_toc"
        else:  # no PDF outline: the indexed sections are the table of contents
            entries = [(tuple(json.loads(r["path"])), r["title"], r["page_start"]) for r in indexed.values()]
            source = "sections"
        roots: list[dict] = []
        known: dict[tuple, tuple[dict, int, bool]] = {}  # path -> (node, depth, shown)
        for path, title, page in entries:
            sid = make_section_id(version_key, path)
            node = {"title": title, "page": page, "section_id": sid if sid in indexed else None}
            parent = next((known[path[:i]] for i in range(len(path) - 1, 0, -1) if path[:i] in known), None)
            depth = parent[1] + 1 if parent else 1
            shown = depth <= max_depth and (parent is None or parent[2])
            known[path] = (node, depth, shown)
            if shown:
                (parent[0].setdefault("children", []) if parent else roots).append(node)
            elif parent and parent[2]:
                parent[0]["children_omitted"] = parent[0].get("children_omitted", 0) + 1
        return {"version_key": version_key, "document_name": doc["document_name"], "release": doc["release"],
                "source": source, "max_depth": max_depth, "toc": roots}


class RulesService:
    """The rule tools' logic over the rulesets of one library; each call reads the current rulesets."""

    def __init__(self, library: Path | str):
        self.library = Path(library)

    def _read(self, kind: str, label: str) -> dict | None:
        try:
            return current_ruleset(self.library, kind)
        except (OSError, ValueError) as exc:
            raise ToolError(f"cannot read the {label} rulesets: {exc}") from exc

    @staticmethod
    def _kind(language: str) -> str:
        try:
            return ruleset_language(language)
        except RulesError as exc:
            raise ToolError(str(exc)) from None

    def _ruleset(self, language: str) -> dict:
        ruleset = self._read(self._kind(language), "Cloud Assurance")
        if ruleset is None:
            raise ToolError(MISSING_RULESET.format(library=self.library))
        return ruleset

    def _rulesets(self, language: str) -> tuple[dict | None, dict | None]:
        """The Cloud Assurance and Studio rulesets for `language` source: Studio only for Gosu, which needs either."""
        kind = self._kind(language)
        if language not in STUDIO_SOURCE_LANGUAGES:
            return self._ruleset(language), None
        ruleset, studio = self._read(kind, "Cloud Assurance"), self._read("studio", "Guidewire Studio")
        if ruleset is None and studio is None:
            raise ToolError(MISSING_GOSU_RULESET.format(library=self.library))
        return ruleset, studio

    def list_assurance_rules(self, language: str = "java") -> dict:
        if language not in RULE_LIST_LANGUAGES:
            raise ToolError(f"unknown language {language!r}; expected {', '.join(RULE_LIST_LANGUAGES[:-1])} or {RULE_LIST_LANGUAGES[-1]}")
        suite = self._read(INSURANCESUITE, "InsuranceSuite Cloud Assurance")
        if language in INSURANCESUITE_LANGUAGES:
            if suite is None:
                raise ToolError(MISSING_INSURANCESUITE_RULESET.format(library=self.library))
            return {INSURANCESUITE: insurancesuite_summary(suite, language)}
        if suite is None:
            ruleset, studio = self._rulesets(language)
        else:
            ruleset = self._read(self._kind(language), "Cloud Assurance")
            studio = self._read("studio", "Guidewire Studio") if language in STUDIO_SOURCE_LANGUAGES else None
        summary = rules_summary(ruleset) if ruleset else {"limits": STUDIO_LIMITS} if studio else {}
        if studio:
            summary["studio"] = studio_summary(studio)
        if suite:
            summary[INSURANCESUITE] = insurancesuite_summary(suite, language)
        return summary

    def check_code(self, code: str, language: str, product: str | None = None, path: str | None = None,
                   style: bool = True) -> dict:
        ruleset, studio = self._rulesets(language)
        products = normalize_products([product]) if product else []
        try:
            return check_all(ruleset, studio, code, language, product=products[0] if products else None, path=path or None,
                             style=style)
        except RulesError as exc:
            raise ToolError(str(exc)) from None

    def _studio(self) -> dict:
        studio = self._read("studio", "Guidewire Studio")
        if studio is None:
            raise ToolError(MISSING_STUDIO_RULESET.format(library=self.library))
        return studio

    def gosu_conventions(self) -> dict:
        studio = self._studio()
        return {"version": studio.get("version"), "conventions": studio.get("conventions") or {}}

    def lookup_gosu_error(self, text: str, limit: int = GOSU_ERROR_LIMIT) -> dict:
        if not text or not text.strip():
            raise ToolError("text must not be empty")
        studio = self._studio()
        if "gosu_errors" not in studio:
            raise ToolError(OLD_STUDIO_RULESET.format(version=studio.get("version"), library=self.library))
        return lookup_gosu_error(studio, text, max(1, min(int(limit), MAX_GOSU_ERROR_LIMIT)))

    def validate_metadata(self, content: str, kind: str, product: str | None = None) -> dict:
        if not content or not content.strip():
            raise ToolError("content must not be empty")
        if kind == PCF:
            return self._validate_pcf(content, product)
        studio = self._studio()
        if not studio.get("schemas") or not isinstance(studio["schemas"], dict):
            raise ToolError(MISSING_SCHEMAS.format(version=studio.get("version"), library=self.library))
        try:
            result = validate_metadata(studio_schemas_dir(self.library, studio["version"]), content, kind, recorded=studio["schemas"])
        except MissingSchemaError as exc:
            raise ToolError(MISSING_SCHEMA_FILE.format(error=exc)) from None
        except RulesError as exc:
            raise ToolError(str(exc)) from None
        return {"version": studio["version"], **result}

    def _validate_pcf(self, content: str, product: str | None) -> dict:
        try:
            schema = pcf_schema(self.library, product)
        except (OSError, ValueError) as exc:
            raise ToolError(str(exc)) from None
        if schema is None:
            raise ToolError(MISSING_PCF_SCHEMA.format(library=self.library))
        try:
            result = validate_metadata(schema["path"], content, PCF, recorded={METADATA_SCHEMAS[PCF]: schema.get("sha256")})
        except MissingSchemaError as exc:
            raise ToolError(MISSING_SCHEMA_FILE.format(error=exc)) from None
        except RulesError as exc:
            raise ToolError(str(exc)) from None
        return {"product": schema["product"], **result}

    def lookup_internal_api(self, symbol: str) -> dict:
        if not symbol or not symbol.strip():
            raise ToolError("symbol must not be empty")
        return lookup_internal_api(self._ruleset("java"), symbol)


def build_server(index_file: Path | str | None = None, embedder_factory: Callable[[], Embedder] | None = None,
                 warmup: bool | None = None, library: Path | str | None = None) -> MCPServer:
    """The `gwdocs` MCP server over `index_file` (default: the configured index) and the rulesets of
    `library` (default: the configured library)."""
    service = DocsService(index_file or index_path(), embedder_factory)
    rules = RulesService(library or library_dir())
    if warmup is None:
        warmup = os.environ.get("GWDOCS_MCP_WARMUP", "1").strip().lower() not in {"0", "false", "no", "off"}

    @asynccontextmanager
    async def lifespan(_server):
        if warmup:  # never blocks the initialize handshake
            threading.Thread(target=service.warm_up, name="gwdocs-embedder-warmup", daemon=True).start()
        yield {}

    server = MCPServer(SERVER_NAME, instructions=INSTRUCTIONS, log_level="WARNING", lifespan=lifespan)
    read_only = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False)

    @server.tool(annotations=read_only)
    def search_docs(
        query: Annotated[str, Field(description="Exact identifiers (class names, properties, endpoints, config keys, "
                                                "e.g. `allowOverwrite`, `GatewayRouteBuilder`) or a natural-language question.")],
        product: Annotated[str | None, Field(description="Only documents tagged with this product, e.g. 'PolicyCenter', "
                                                         "'IntegrationGateway', 'AppEvents'.")] = None,
        release: Annotated[str | None, Field(description="Exact release string as listed by list_documents. Usually "
                                                         "omit it: most documents report 'Latest' or none, so it hides "
                                                         "them. Use only with doc_id + include_superseded to compare "
                                                         "versions of one document.")] = None,
        doc_id: Annotated[str | None, Field(description="Only this document (doc_id from list_documents).")] = None,
        include_superseded: Annotated[bool, Field(description="Also search older, superseded document versions.")] = False,
        limit: Annotated[int, Field(description=f"Number of hits (1-{MAX_LIMIT}).")] = DEFAULT_LIMIT,
    ) -> TextContent:
        """Hybrid (keyword + semantic) search over the Guidewire documentation; returns ranked passages.

        Use exact identifiers (class names, properties, endpoints, error messages) or a natural-language
        question. Each hit has the document, release, section path, pages and a passage text cut to about
        1200 characters (`truncated`). Hits are excerpts: follow up with get_section(section_id) to read the
        full section before answering, and cite document name, release and pages.
        """
        return _json(service.search_docs(query, product, release, doc_id, include_superseded, limit))

    @server.tool(annotations=read_only)
    def get_section(
        section_id: Annotated[str, Field(description="section_id from search_docs, get_toc or get_page.")],
        include_subsections: Annotated[bool, Field(description="Also include the markdown of all nested subsections.")] = False,
        offset: Annotated[int, Field(description="Character offset to continue from (the previous next_offset).")] = 0,
        max_chars: Annotated[int, Field(description="Maximum markdown characters to return "
                                                    f"({MIN_SECTION_CHARS}-{MAX_SECTION_CHARS}).")] = DEFAULT_SECTION_CHARS,
    ) -> TextContent:
        """Read a documentation section as markdown (text, tables, code listings, image references).

        Returns its path, document, release, pages and child sections (section_id + title; read them with
        another get_section call or include_subsections=true). When a hit is too narrow, read
        `parent_section_id` (null at the top level) for the surrounding context. Long sections are paginated on block
        boundaries: when `next_offset` is not null, call again with offset=next_offset for the rest.
        Images appear as `![alt](images/...)`; fetch them with get_image.
        """
        return _json(service.get_section(section_id, include_subsections, offset, max_chars))

    @server.tool(annotations=read_only)
    def get_page(
        version_key: Annotated[str, Field(description="Document version, '<doc_id>/<version_id>' as in search hits.")],
        page: Annotated[int, Field(description="1-based PDF page number, as cited in search hits.")],
    ) -> TextContent:
        """Read one PDF page of a document version as markdown, with the section paths (and section_ids) it
        spans. Useful to check a citation or read content around a page boundary.
        """
        return _json(service.get_page(version_key, page))

    @server.tool(annotations=read_only)
    def list_documents() -> TextContent:
        """List the indexed documentation: one entry per document version with version_key, doc_id, name,
        status (current or superseded), release, revision, products, page count and chunk count.
        """
        return _json(service.list_documents())

    @server.tool(annotations=read_only)
    def get_image(
        version_key: Annotated[str, Field(description="Document version, '<doc_id>/<version_id>'.")],
        image_path: Annotated[str, Field(description="Image path relative to the version as written in the markdown, "
                                                     "e.g. 'images/p13_1.png'.")],
    ) -> Image:
        """Fetch an image (diagram, screenshot) referenced from section or page markdown as `![alt](images/...)`."""
        return service.get_image(version_key, image_path)

    @server.tool(annotations=read_only)
    def get_toc(
        version_key: Annotated[str, Field(description="Document version, '<doc_id>/<version_id>' from list_documents.")],
        max_depth: Annotated[int, Field(description=f"Levels to return (1-{MAX_TOC_DEPTH}); deeper entries are "
                                                    "counted in children_omitted.")] = 3,
    ) -> TextContent:
        """Table of contents of a document version as a tree of titles, pages and section_ids, to browse a
        document without searching. Read an entry with get_section(section_id); entries whose section_id is
        null have no indexed section of their own (use get_page with their page instead).
        """
        return _json(service.get_toc(version_key, max_depth))

    @server.tool(annotations=read_only)
    def list_assurance_rules(
        language: Annotated[str, Field(description="Source language of the code to write: 'java' or 'gosu' (both use the "
                                                   "current Java plugin ruleset; 'gosu' also lists the Guidewire Studio "
                                                   "inspections), or 'xml', 'json' or 'yaml' (only the InsuranceSuite "
                                                   "Cloud Assurance rules of that language).")] = "java",
    ) -> TextContent:
        """List the Guidewire Cloud Assurance rules of the current plugin ruleset: version, and per rule its id,
        title, standard, level, description, products it applies to (empty = all), whether check_code checks it,
        and pattern counts. Reference rules (id + title) are named but not checked. For language='gosu' with an
        imported Guidewire Studio ruleset, a `studio` section adds the Studio inspections (id, title, group,
        language, level, enabled_by_default, description, checked, and `style: true` on the style inspections
        check_code leaves out with style=false). With an imported InsuranceSuite Cloud Assurances plugin, an
        `insurancesuite` section (version, studio_version, rules) lists its rules of the requested language plus those
        without one (id, title, language, standard, level, description, checked: false; check_code does not check
        them); language='xml', 'json' or 'yaml' returns only that section. Call it before writing Guidewire Java or Gosu
        code; look up internal-API replacements with lookup_internal_api.
        """
        return _json(rules.list_assurance_rules(language))

    @server.tool(annotations=read_only)
    def check_code(
        code: Annotated[str, Field(description="The Java or Gosu source to check (a whole file or a snippet with its imports).")],
        language: Annotated[str, Field(description="'java' or 'gosu' (Gosu `uses` lines are read as imports).")],
        product: Annotated[str | None, Field(description="The product the code is for, e.g. 'IntegrationGateway' or "
                                                         "'PolicyCenter'; rules of other products are skipped.")] = None,
        path: Annotated[str | None, Field(description="The file path, if any; file-system rules skip paths under /src/test/.")] = None,
        style: Annotated[bool, Field(description="Run the Guidewire Studio style checks on Gosu (XT-009 redundant semicolon, "
                                                 "XT-005 line length, XT-019 private field name). Default true: keep it on "
                                                 "for code you generate. Set false when checking existing code where only "
                                                 "defects matter; the other checks are not affected.")] = True,
    ) -> TextContent:
        """Check Guidewire Java or Gosu code against the current Cloud Assurance ruleset and, for Gosu, the
        Guidewire Studio inspections of the current Studio ruleset.

        Returns the ruleset version (`studio_version` too when the Studio inspections ran), findings (rule_id,
        standard, level, line, match, message and, when known, replacement; Studio findings carry inspection ids
        such as XT-026) and `limits`: text checks of imports, qualified names and call patterns, not the plugins'
        type analysis. Run it on generated code and fix the findings before presenting it. style=false leaves out
        the Studio style checks (for existing code where only defects matter).
        """
        return _json(rules.check_code(code, language, product, path, style))

    @server.tool(annotations=read_only)
    def lookup_internal_api(
        symbol: Annotated[str, Field(description="A qualified class or member, e.g. 'com.guidewire.x.Util' or "
                                                 "'com.guidewire.x.Util.method()'.")],
    ) -> TextContent:
        """Look up a Guidewire internal API in the current ruleset: its replacement, level and whether it must be
        removed (`match`), else the entries of the same class or starting with the symbol (`related`, at most
        20, `truncated` when there are more).
        """
        return _json(rules.lookup_internal_api(symbol))

    @server.tool(annotations=read_only)
    def get_gosu_conventions() -> TextContent:
        """The Gosu conventions of the current Guidewire Studio ruleset: `version` and `conventions` with the Gosu and
        Java code style (options, indent, import layout), the Gosu live templates, the file templates and the
        formatter samples. Call it once before writing Gosu and follow it.
        """
        return _json(rules.gosu_conventions())

    @server.tool(annotations=read_only)
    def lookup_gosu_error(
        text: Annotated[str, Field(description="A Gosu compiler message as Studio or the build prints it (the file and line "
                                               "prefix may stay), or a message key of the catalog.")],
        limit: Annotated[int, Field(description=f"Maximum catalog entries to return (1-{MAX_GOSU_ERROR_LIMIT}).")] = GOSU_ERROR_LIMIT,
    ) -> TextContent:
        """Find the Gosu compiler message catalog entries of the current Guidewire Studio ruleset for a key or a printed
        compiler message. Use it when a Gosu compile error from Studio or the build needs interpreting: the key names
        the error and the template shows which parts of the message are the arguments.

        Returns `version`, `text`, `matches` ({key, message}: the exact key, then the templates the message matches with
        each `{n}` standing for any text, longest first; only when none match, the templates sharing the most words) and
        `truncated` when more entries matched than `limit`.
        """
        return _json(rules.lookup_gosu_error(text, limit))

    @server.tool(annotations=read_only)
    def validate_metadata(
        content: Annotated[str, Field(description="The whole XML document, e.g. the content of an .eti, .etx, .tti, .ttx or .pcf file.")],
        kind: Annotated[Literal["entity", "typelist", "pcf"], Field(description="'entity' for .eti/.etx/.eto (checked against "
                                                                                "datamodel.xsd), 'typelist' for .tti/.ttx/.tix (checked "
                                                                                "against typelists.xsd) or 'pcf' for .pcf (checked against "
                                                                                "the pcf.xsd of the product).")],
        product: Annotated[str | None, Field(description="For kind='pcf': the product whose PCF schema to use, e.g. 'ClaimCenter' "
                                                         "(each application has its own pcf.xsd); default: the only product "
                                                         "imported. Ignored for 'entity' and 'typelist'.")] = None,
    ) -> TextContent:
        """Validate Guidewire entity or typelist metadata XML against the metadata schema of the current Guidewire Studio
        ruleset (datamodel.xsd for kind='entity', typelists.xsd for kind='typelist'), or a PCF file against the pcf.xsd
        imported with its application (kind='pcf', with `product` when several applications were imported). Run it on
        generated metadata and PCF files and fix the errors before presenting them.

        Returns `version` (`product` for kind='pcf'), `schema`, `valid` and `errors` ({line, column, message} in document
        order; malformed XML is a single parser error; entities are never expanded). It checks the structure against the
        schema only, not whether the entities, typelists or columns the document references exist, nor PCF widget ids,
        referenced PCF files, entities or Gosu expressions inside attributes.
        """
        return _json(rules.validate_metadata(content, kind, product))

    return server


def main() -> int:
    logging.basicConfig(level=logging.WARNING, stream=sys.stderr, format="%(levelname)s %(name)s: %(message)s")
    build_server().run("stdio")
    return 0


if __name__ == "__main__":
    sys.exit(main())
