"""Render Docling picture regions with PyMuPDF and drop page decorations."""
import hashlib
from collections import defaultdict
from dataclasses import dataclass

import pymupdf

DPI = 150
# An image whose content shows up on more distinct pages than this is a page decoration (logo).
MAX_DECORATION_PAGES = 3
MIN_SIDE_PX = 32
# An embedded image covering this share of the picture region identifies the picture.
EMBEDDED_COVERAGE = 0.5


@dataclass
class RenderedImage:
    page: int
    key: str  # identity used for decoration detection
    sha256: str  # of the PNG bytes
    png: bytes
    width: int
    height: int
    caption: str
    filename: str = ""


def _embedded_key(page: pymupdf.Page, rect: pymupdf.Rect) -> str | None:
    """Digest of the embedded image that dominates `rect`, if any.

    Docling's picture bbox jitters by a fraction of a point between pages, which changes the
    rendered pixels; the embedded image digest stays stable for repeated logos.
    """
    area = rect.get_area()
    if not area:
        return None
    for info in page.get_image_info(hashes=True):
        overlap = (pymupdf.Rect(info["bbox"]) & rect).get_area()
        if overlap / area >= EMBEDDED_COVERAGE and overlap / max(pymupdf.Rect(info["bbox"]).get_area(), 1e-6) >= EMBEDDED_COVERAGE:
            return "embedded:" + info["digest"].hex()
    return None


def render_picture(page: pymupdf.Page, rect: pymupdf.Rect, caption: str) -> RenderedImage:
    clip = rect & page.rect
    pix = page.get_pixmap(clip=clip, dpi=DPI)
    png = pix.tobytes("png")
    sha = hashlib.sha256(png).hexdigest()
    return RenderedImage(
        page=page.number + 1,
        key=_embedded_key(page, clip) or "png:" + sha,
        sha256=sha,
        png=png,
        width=pix.width,
        height=pix.height,
        caption=caption,
    )


def select_images(
    images: list[RenderedImage], max_pages: int = MAX_DECORATION_PAGES, min_px: int = MIN_SIDE_PX
) -> tuple[list[RenderedImage], dict[str, int]]:
    """Keep real images; drop decorations (same key on > max_pages pages) and tiny regions."""
    pages_by_key: dict[str, set[int]] = defaultdict(set)
    for image in images:
        pages_by_key[image.key].add(image.page)
    kept, dropped = [], {"decoration": 0, "tiny": 0}
    for image in images:
        if len(pages_by_key[image.key]) > max_pages:
            dropped["decoration"] += 1
        elif image.width < min_px or image.height < min_px:
            dropped["tiny"] += 1
        else:
            kept.append(image)
    return kept, dropped
