"""Turn a Docling document into ordered blocks, repairing code and images with PyMuPDF."""
import re
from dataclasses import dataclass, field

import pymupdf
from docling.datamodel.base_models import InputFormat
from docling.datamodel.pipeline_options import PdfPipelineOptions
from docling.document_converter import DocumentConverter, PdfFormatOption
from docling_core.types.doc import (
    CodeItem,
    ContentLayer,
    DocItemLabel,
    GroupItem,
    GroupLabel,
    ListItem,
    PictureItem,
    TableItem,
    TextItem,
)
from docling_core.types.doc.document import DoclingDocument

from gwdocs.ingest.code import CodeLayout, detect_language, is_monospace, join_code, layout_code, page_spans, to_spans
from gwdocs.ingest.images import RenderedImage, render_picture

NOTE_PREFIX = re.compile(r"^(IMPORTANT|NOTE|WARNING|CAUTION|TIP|Important|Note|Warning|Caution|Tip):")
# Vertical gap (points) under which two code fragments are treated as one listing.
CODE_MERGE_GAP = 12.0
# A code fragment made only of closing punctuation (e.g. a lone "}") ends the listing before it.
_CLOSERS = re.compile(r"[\s})\];,]+")
_SKIPPED_LABELS = {DocItemLabel.PAGE_HEADER, DocItemLabel.PAGE_FOOTER, DocItemLabel.DOCUMENT_INDEX}


@dataclass
class Block:
    kind: str  # heading | paragraph | list_item | table | code | image | note
    page: int
    text: str
    bbox: list[float]  # [x0, y0, x1, y1] in PDF points, top-left origin (PyMuPDF convention)
    section_path: list[str] = field(default_factory=list)
    id: str = ""
    image: RenderedImage | None = field(default=None, repr=False)
    page_end: int = 0  # last page of a block continued across page breaks; defaults to `page`
    code: CodeLayout | None = field(default=None, repr=False)  # unfenced code of code blocks

    def __post_init__(self):
        self.page_end = self.page_end or self.page

    def to_json(self) -> dict:
        return {
            "id": self.id,
            "kind": self.kind,
            "page": self.page,
            "page_end": self.page_end,
            "section_path": self.section_path,
            "text": self.text,
            "bbox": [round(v, 2) for v in self.bbox],
        }


def make_converter() -> DocumentConverter:
    options = PdfPipelineOptions(do_ocr=False, do_table_structure=True)
    return DocumentConverter(format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=options)})


def _rect(provs: list, pdf: pymupdf.Document) -> tuple[int, pymupdf.Rect]:
    """Page and top-left rect of the first provenance, widened by later ones on the same page."""
    page_no = provs[0].page_no
    page = pdf[page_no - 1]
    rect = pymupdf.Rect()
    for prov in provs:
        if prov.page_no == page_no:
            # Docling reports BOTTOMLEFT boxes for PDFs; PyMuPDF wants top-left.
            bbox = prov.bbox.to_top_left_origin(page_height=page.rect.height)
            rect |= pymupdf.Rect(*bbox.as_tuple())
    return page_no, rect


def _walk(doc: DoclingDocument, node, list_depth: int = 0):
    """Yield (item, list_depth) for body leaves in reading order; inline groups stay whole."""
    for ref in node.children:
        item = ref.resolve(doc)
        if item.content_layer != ContentLayer.BODY:
            continue
        if isinstance(item, GroupItem):
            if item.label == GroupLabel.INLINE:
                yield item, list_depth
            else:
                is_list = item.label in (GroupLabel.LIST, GroupLabel.ORDERED_LIST)
                yield from _walk(doc, item, list_depth + is_list)
        else:
            yield item, list_depth
            if not isinstance(item, (PictureItem, TableItem)):
                yield from _walk(doc, item, list_depth)


def _inline_text(doc: DoclingDocument, group: GroupItem) -> tuple[str, list]:
    parts, provs = [], []
    for ref in group.children:
        child = ref.resolve(doc)
        if getattr(child, "text", ""):
            parts.append(child.text.strip())
        provs.extend(getattr(child, "prov", []) or [])
    return " ".join(p for p in parts if p), provs


def _fence(code: str, lang: str | None = None) -> str:
    return f"```{detect_language(code) if lang is None else lang}\n{code}\n```"


def _fence_lang(fenced: str) -> str:
    return fenced.split("\n", 1)[0].removeprefix("```")


def _code_layout(page: pymupdf.Page, rect: pymupdf.Rect) -> CodeLayout:
    return layout_code(to_spans(page_spans(page, rect)))


def _text_block(kind: str, text: str, list_depth: int, item) -> str:
    if kind == "list_item":
        marker = item.marker if isinstance(item, ListItem) and item.enumerated and item.marker else "-"
        return "  " * max(0, list_depth - 1) + f"{marker} {text}"
    if kind == "note":
        return f"> {text}"
    return text


def _classify(item, text: str, pdf_page: pymupdf.Page, rect: pymupdf.Rect) -> str:
    label = item.label
    if label in (DocItemLabel.SECTION_HEADER, DocItemLabel.TITLE):
        # Bold run-in labels such as "See also:" are tagged as headers but do not open sections.
        return "paragraph" if text.endswith(":") else "heading"
    if isinstance(item, CodeItem):
        return "code"
    if isinstance(item, ListItem):
        return "list_item"
    if NOTE_PREFIX.match(text):
        return "note"
    if is_monospace(page_spans(pdf_page, rect)):
        return "code"
    return "paragraph"


def extract_blocks(doc: DoclingDocument, pdf: pymupdf.Document) -> list[Block]:
    """Blocks of one converted Docling document, in reading order."""
    caption_refs = {cap.cref for item in [*doc.tables, *doc.pictures] for cap in item.captions}
    blocks: list[Block] = []
    for item, list_depth in _walk(doc, doc.body):
        if isinstance(item, GroupItem):
            text, provs = _inline_text(doc, item)
            if not text or not provs:
                continue
            page_no, rect = _rect(provs, pdf)
            blocks.append(Block("paragraph", page_no, text, list(rect)))
            continue
        if not getattr(item, "prov", None) or item.label in _SKIPPED_LABELS or item.self_ref in caption_refs:
            continue
        page_no, rect = _rect(item.prov, pdf)
        pdf_page = pdf[page_no - 1]
        if isinstance(item, PictureItem):
            image = render_picture(pdf_page, rect, item.caption_text(doc).strip())
            blocks.append(Block("image", page_no, "", list(rect), image=image))
        elif isinstance(item, TableItem):
            table = item.export_to_markdown(doc=doc).strip()
            caption = item.caption_text(doc).strip()
            if table:
                blocks.append(Block("table", page_no, f"**{caption}**\n\n{table}" if caption else table, list(rect)))
        elif isinstance(item, TextItem):
            text = " ".join(item.text.split())
            if not text:
                continue
            kind = _classify(item, text, pdf_page, rect)
            code = None
            if kind == "code":
                # Docling flattens code; fall back to its text only when PyMuPDF finds nothing.
                code = _code_layout(pdf_page, rect)
                if not code.text:
                    code = CodeLayout(item.text, rect.x0, 0.0)
                body = _fence(code.text)
            elif kind == "paragraph" and item.label in (DocItemLabel.SECTION_HEADER, DocItemLabel.TITLE):
                body = f"**{text}**"
            else:
                body = _text_block(kind, text, list_depth, item)
            blocks.append(Block(kind, page_no, body, list(rect), code=code))
    return merge_lone_closers(_merge_code(_reorder_code_in_lists(blocks), pdf))


def _reorder_code_in_lists(blocks: list[Block]) -> list[Block]:
    """Move code that Docling emitted after a list back under the list item it belongs to.

    Docling yields a whole list group before code samples that sit between its items, so a
    code block can follow list items that are physically below it on the same page.
    """
    out: list[Block] = []
    for block in blocks:
        pos = len(out)
        if block.kind == "code":
            while pos and out[pos - 1].kind == "list_item" and out[pos - 1].page == block.page and out[pos - 1].bbox[1] > block.bbox[1]:
                pos -= 1
        out.insert(pos, block)
    return out


def _merge_code(blocks: list[Block], pdf: pymupdf.Document) -> list[Block]:
    """Join code fragments that Docling split (e.g. a listing's first line read as text)."""
    out: list[Block] = []
    for block in blocks:
        prev = out[-1] if out else None
        if (
            prev is not None
            and block.kind == prev.kind == "code"
            and block.page == prev.page
            and -2 <= block.bbox[1] - prev.bbox[3] <= CODE_MERGE_GAP
        ):
            rect = pymupdf.Rect(prev.bbox) | pymupdf.Rect(block.bbox)
            code = _code_layout(pdf[block.page - 1], rect)
            if code.text:
                prev.bbox, prev.text, prev.code = list(rect), _fence(code.text), code
                continue
        out.append(block)
    return out


def _joinable(prev: Block | None, block: Block) -> bool:
    return prev is not None and block.kind == prev.kind == "code" and block.code is not None and prev.code is not None


def merge_lone_closers(blocks: list[Block]) -> list[Block]:
    """Fold code fragments made only of closing punctuation into the code block before them.

    The two parts are joined in their vertical order on the page, since Docling sometimes emits
    such a fragment before the one above it.
    """
    out: list[Block] = []
    for block in blocks:
        prev = out[-1] if out else None
        if _joinable(prev, block) and block.page == prev.page and _CLOSERS.fullmatch(block.code.text):
            upper, lower = (prev, block) if prev.bbox[1] <= block.bbox[1] else (block, prev)
            code = join_code(upper.code, lower.code)
            lang = _fence_lang(prev.text) or None
            prev.code, prev.text = code, _fence(code.text, lang)
            prev.bbox = list(pymupdf.Rect(prev.bbox) | pymupdf.Rect(block.bbox))
            continue
        out.append(block)
    return out


def merge_page_continuations(blocks: list[Block]) -> list[Block]:
    """Join code listings split by page breaks.

    `blocks` must already be free of page furniture (decoration images, running headers), so a
    code block directly followed by a code block on the next page is one listing: the last body
    block of a page continued by the first body block of the next. The merged block keeps the
    first page, bbox and fence language and records the last page in `page_end`.
    """
    out: list[Block] = []
    for block in blocks:
        prev = out[-1] if out else None
        if _joinable(prev, block) and block.page == prev.page_end + 1:
            code = join_code(prev.code, block.code)
            prev.code, prev.text = code, _fence(code.text, _fence_lang(prev.text) or None)
            prev.page_end = block.page_end
            continue
        out.append(block)
    return out
