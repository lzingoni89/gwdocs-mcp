"""Embedding models behind a small protocol so tests can use a fast deterministic fake."""

import re
from typing import Protocol

from gwdocs.config import embed_model

BGE_QUERY_PREFIX = "Represent this sentence for searching relevant passages: "


def token_windows(count: int, size: int, stride: int) -> list[tuple[int, int]]:
    """`[start, end)` ranges of at most `size` tokens starting every `stride` tokens, the last one ending at `count`."""
    spans, start = [], 0
    while True:
        spans.append((start, min(start + size, count)))
        if start + size >= count:
            return spans
        start += stride


class Embedder(Protocol):
    model_id: str

    @property
    def dim(self) -> int: ...

    @property
    def max_tokens(self) -> int:
        """Tokens the model reads from one input, special tokens included; it ignores the rest."""
        ...

    def count_tokens(self, text: str) -> int:
        """Tokens of `text` as the model would read it, special tokens included."""
        ...

    def split_tokens(self, text: str, size: int, stride: int) -> list[str]:
        """Pieces of `text` of at most `size` tokens (no special tokens), starting every `stride` tokens and
        together covering all of it."""
        ...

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

    @property
    def max_tokens(self) -> int:
        return int(self.model.max_seq_length)

    def count_tokens(self, text: str) -> int:
        # verbose=False: measuring a text longer than the model window is expected, not worth a warning.
        return len(self.model.tokenizer(text, add_special_tokens=True, verbose=False)["input_ids"])

    def split_tokens(self, text: str, size: int, stride: int) -> list[str]:
        """Slices of the original text at token boundaries (character offsets), so spacing survives."""
        offsets = self.model.tokenizer(text, add_special_tokens=False, return_offsets_mapping=True, verbose=False)["offset_mapping"]
        if not offsets:
            return [text]
        return [text[offsets[start][0] : offsets[end - 1][1]] for start, end in token_windows(len(offsets), size, stride)]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        vectors = self.model.encode(texts, batch_size=self.batch_size, normalize_embeddings=True, convert_to_numpy=True)
        return vectors.tolist()

    def embed_query(self, text: str) -> list[float]:
        vector = self.model.encode([self.query_prefix + text], normalize_embeddings=True, convert_to_numpy=True)[0]
        return vector.tolist()
