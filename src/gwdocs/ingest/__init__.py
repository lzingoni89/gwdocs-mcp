"""PDF ingestion: PDF -> markdown, blocks, images and manifest per document version.

`ingest_pdf` is resolved lazily because the pipeline imports Docling, which takes seconds to load;
light modules (`version`, `quality`) stay importable without it.
"""

from gwdocs.ingest.version import PIPELINE_VERSION

__all__ = ["PIPELINE_VERSION", "ingest_pdf"]


def __getattr__(name: str):
    if name == "ingest_pdf":
        from gwdocs.ingest.pipeline import ingest_pdf

        return ingest_pdf
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
