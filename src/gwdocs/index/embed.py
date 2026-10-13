"""Embedding models behind a small protocol so tests can use a fast deterministic fake."""
import re
from typing import Protocol

from gwdocs.config import embed_model

BGE_QUERY_PREFIX = "Represent this sentence for searching relevant passages: "


class Embedder(Protocol):
    model_id: str

    @property
    def dim(self) -> int: ...

    def embed_documents(self, texts: list[str]) -> list[list[float]]: ...

    def embed_query(self, text: str) -> list[float]: ...


class SentenceTransformerEmbedder:
    """Local sentence-transformers model on CPU, loaded on first use; vectors are L2-normalized."""

    def __init__(self, model_id: str | None = None, batch_size: int = 16, device: str = "cpu"):
        self.model_id = model_id or embed_model()
        self.batch_size = batch_size
        self.device = device
        self._model = None
        # English BGE models expect an instruction on queries (not on passages); bge-m3 does not.
        self.query_prefix = BGE_QUERY_PREFIX if re.search(r"bge-.*-en", self.model_id.lower()) else ""

    @property
    def model(self):
        if self._model is None:
            from sentence_transformers import SentenceTransformer

            self._model = SentenceTransformer(self.model_id, device=self.device)
        return self._model

    @property
    def dim(self) -> int:
        return int(self.model.get_embedding_dimension())

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        vectors = self.model.encode(texts, batch_size=self.batch_size, normalize_embeddings=True, convert_to_numpy=True)
        return vectors.tolist()

    def embed_query(self, text: str) -> list[float]:
        vector = self.model.encode([self.query_prefix + text], normalize_embeddings=True, convert_to_numpy=True)[0]
        return vector.tolist()
