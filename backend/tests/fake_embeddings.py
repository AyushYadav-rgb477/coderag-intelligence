"""An embedding model for tests that need vectors, but not their meaning."""

import hashlib
import math
from collections.abc import Sequence

from app.chunking.tokenizer import EmbeddingTokenizer
from app.embeddings.model import DIMENSIONS, EmbeddingModel, EmbeddingVersion, Vector


class FakeEmbeddingModel(EmbeddingModel):
    """Gives the same text the same vector on every computer. Similar texts get unrelated vectors.

    It inherits the checks of inputs and vectors, so it rejects what the real model rejects.
    """

    def __init__(self, tokenizer: EmbeddingTokenizer | None = None) -> None:
        super().__init__(tokenizer or EmbeddingTokenizer())
        self.inputs: list[str] = []

    @property
    def version(self) -> EmbeddingVersion:
        return EmbeddingVersion("fake", "1")

    def _encode(self, texts: Sequence[str]) -> list[Vector]:
        self.inputs.extend(texts)
        return [self._vector(text) for text in texts]

    def _vector(self, text: str) -> Vector:
        digest = hashlib.shake_256(text.encode()).digest(DIMENSIONS)
        values = [byte - 127.5 for byte in digest]  # Never 0, so the length is never 0.
        length = math.hypot(*values)
        return tuple(value / length for value in values)
