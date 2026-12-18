"""Spike: locate probe pages and summarize PDF structure."""

import sys

import pymupdf

doc = pymupdf.open(sys.argv[1])
print("pages:", doc.page_count, "| toc entries:", len(doc.get_toc()))
print("toc levels:", sorted({lvl for lvl, _, _ in doc.get_toc()}))
print("first toc:", doc.get_toc()[:4])
for needle in ["Optional client settings in build.gradle", "extends RouteBuilder", "Configure App Events Kafka properties"]:
    hits = [p.number + 1 for p in doc if p.search_for(needle)]
    print(f"{needle!r}: pages {hits[:6]}")
img_pages = [p.number + 1 for p in doc if p.get_images()]
print("pages with images:", len(img_pages), img_pages[:25])
sizes = {}
for p in doc:
    for img in p.get_images():
        w, h = img[2], img[3]
        bucket = "icon(<64px)" if max(w, h) < 64 else "small(<300px)" if max(w, h) < 300 else "large"
        sizes[bucket] = sizes.get(bucket, 0) + 1
print("image size buckets:", sizes)
print("metadata:", doc.metadata)
