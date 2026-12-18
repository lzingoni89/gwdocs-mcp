"""Spike: compare pymupdf4llm and Docling on probe pages of a Guidewire PDF."""

import sys
import time
from collections import Counter
from pathlib import Path

import pymupdf
import pymupdf4llm

pdf, out = sys.argv[1], Path(sys.argv[2])
pages = [13, 14, 37, 55, 167]  # 1-based probe pages
out.mkdir(parents=True, exist_ok=True)

doc = pymupdf.open(pdf)
xrefs = Counter(img[0] for p in doc for img in p.get_images())
print("distinct image xrefs:", len(xrefs), "| most repeated:", xrefs.most_common(3))
print("images on probe pages:", {n: [i[0] for i in doc[n - 1].get_images()] for n in pages})

t = time.time()
md = pymupdf4llm.to_markdown(pdf, pages=[n - 1 for n in pages], page_chunks=False)
(out / "pymupdf4llm.md").write_text(md, encoding="utf-8")
print(f"pymupdf4llm: {time.time() - t:.1f}s, {len(md)} chars")

from docling.datamodel.base_models import InputFormat
from docling.datamodel.pipeline_options import PdfPipelineOptions
from docling.document_converter import DocumentConverter, PdfFormatOption

opts = PdfPipelineOptions(do_ocr=False, do_table_structure=True, generate_picture_images=True)
conv = DocumentConverter(format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=opts)})
t = time.time()
parts = []
for n in pages:
    res = conv.convert(pdf, page_range=(n, n))
    parts.append(f"\n\n<!-- page {n} -->\n\n" + res.document.export_to_markdown())
    print(f"docling page {n}: tables={len(res.document.tables)} pictures={len(res.document.pictures)}")
(out / "docling.md").write_text("".join(parts), encoding="utf-8")
print(f"docling: {time.time() - t:.1f}s")
