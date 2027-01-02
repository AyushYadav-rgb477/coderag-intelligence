"""The interface of embedding models, with the checks that are the same for each of them."""

import math
from abc import ABC, abstractmethod
from dataclasses import dataclass

from app.chunking.limits import MAX_TOKENS
from app.chunking.tokenizer import EmbeddingTokenizer

# A vector of length 1. The similarity of two of them is their dot product.
Vector = tuple[float, ...]

DIMENSIONS = 384

# The model was trained with this text before questions, and without it before what is searched.
QUESTION_INSTRUCTION = "Represent this sentence for searching relevant passages: "

# The model calculates with 32-bit numbers, so the length of a vector is never exactly 1.
LENGTH_TOLERANCE = 1e-5


class EmbeddingInputError(ValueError):
    """A text cannot be embedded. The message can be shown to users and never repeats the text."""


class EmbeddingError(Exception):
    """The embedding model does not work as expected. The message can be shown to users."""


@dataclass(frozen=True, slots=True)
class EmbeddingVersion:
    """Vectors can be compared only if both parts are the same. See ADR 0007."""

    model: str
    revision: str


class EmbeddingModel(ABC):
    """Turns texts into vectors. Implementations provide ``version`` and ``_encode``.

    Loading a model is slow and needs much memory, so create one and use it for everything.
    """

    dimensions = DIMENSIONS

    def __init__(self, tokenizer: EmbeddingTokenizer) -> None:
        self._tokenizer = tokenizer

    @property
    @abstractmethod
    def version(self) -> EmbeddingVersion:
        """What created the vectors. Reading it does not load the model."""

    @abstractmethod
    def _encode(self, text: str) -> Vector:
        """Return the vector of a complete input that is within the limit."""

    def embed_chunk(self, text: str) -> Vector:
        """Return the vector of the embedding text of a chunk, with its header.

        Raises:
            EmbeddingInputError: The text is empty or has too many tokens.
            EmbeddingError: The model failed.
        """
        return self._embed(text, "")

    def embed_question(self, question: str) -> Vector:
        """Return the vector of a question, which gets an instruction before it.

        Raises:
            EmbeddingInputError: The question is empty or has too many tokens.
            EmbeddingError: The model failed.
        """
        return self._embed(question, QUESTION_INSTRUCTION)

    def _embed(self, text: str, instruction: str) -> Vector:
        if not text.strip():
            raise EmbeddingInputError("The text is empty.")
        complete = instruction + text
        tokens = self._tokenizer.count_input(complete)
        if tokens > MAX_TOKENS:
            raise EmbeddingInputError(
                f"The text is too long. It has {tokens} tokens, including "
                f"{'the instruction and ' if instruction else ''}the special tokens, and the "
                f"embedding model accepts {MAX_TOKENS}."
            )
        vector = self._encode(complete)
        if len(vector) != self.dimensions:
            raise EmbeddingError(
                f"The embedding model returned {len(vector)} instead of {self.dimensions} numbers."
            )
        # Also wrong for infinite numbers and for NaN, which is never close to anything.
        if not math.isclose(math.hypot(*vector), 1, rel_tol=0, abs_tol=LENGTH_TOLERANCE):
            raise EmbeddingError("The embedding model returned a vector that is not normalized.")
        return vector
