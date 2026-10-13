"""Search index over ingested document versions: chunks, SQLite FTS5 + sqlite-vec, hybrid search."""
from gwdocs.index.chunking import Chunk, chunk_blocks
from gwdocs.index.embed import Embedder, SentenceTransformerEmbedder
from gwdocs.index.retrieve import get_page, get_section, list_documents, resolve_image
from gwdocs.index.schema import EmbeddingModelMismatch, SchemaVersionError, SearchIndexError, open_index
from gwdocs.index.search import Hit, search
from gwdocs.index.store import index_version, rebuild_vectors, remove_version

__all__ = [
    "Chunk",
    "Embedder",
    "EmbeddingModelMismatch",
    "Hit",
    "SchemaVersionError",
    "SearchIndexError",
    "SentenceTransformerEmbedder",
    "chunk_blocks",
    "get_page",
    "get_section",
    "index_version",
    "list_documents",
    "open_index",
    "rebuild_vectors",
    "remove_version",
    "resolve_image",
    "search",
]
