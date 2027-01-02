"""The interface of embedding models, with the checks that are the same for each of them."""

import math
from abc import ABC, abstractmethod
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass

from app.chunking.limits import MAX_TOKENS
from app.chunking.tokenizer import EmbeddingTokenizer
from app.ingestion.deadline import Deadline

# A vector of length 1. The similarity of two of them is their dot product.
Vector = tuple[float, ...]

DIMENSIONS = 384

# The model was trained with this text before questions, and without it before what is searched.
QUESTION_INSTRUCTION = "Represent this sentence for searching relevant passages: "

# The model calculates with 32-bit numbers, so the length of a vector is never exactly 1.
LENGTH_TOLERANCE = 1e-5

# How many texts the model gets at once. ADR 0020 has the measurements. More is not faster on a CPU,
# but needs more memory and can exceed the deadline by more.
BATCH_SIZE = 8

# How many texts are sorted by length before they are divided into batches. All texts of a batch are
# filled up to the longest one, which wastes time if their lengths differ.
WINDOW_SIZE = 64


class EmbeddingInputError(ValueError):
    """A text cannot be embedded. The message can be shown to users and never repeats the text."""


class EmbeddingError(Exception):
    """The embedding model does not work as expected. The message can be shown to users."""


@dataclass(frozen=True, slots=True)
class _Input:
    """A complete input that is within the limit."""

    position: int  # In its window.
    tokens: int
    text: str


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

    def _prepare(self) -> None:  # noqa: B027
        """Do what is needed once before the first vector, such as loading the model."""

    @abstractmethod
    def _encode(self, texts: Sequence[str]) -> list[Vector]:
        """Return the vectors of complete inputs that are within the limit, in the same order.

        There are between 1 and ``BATCH_SIZE`` of them.
        """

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

    def embed_chunks(self, texts: Iterable[str], deadline: Deadline) -> Iterator[Vector]:
        """Yield the vector of each text as ``embed_chunk`` does, in the same order.

        At most ``WINDOW_SIZE`` texts are read ahead. The next ones are read only after all vectors
        of these were taken, so memory does not depend on the number of texts. Nothing happens
        before the first vector is requested.

        The deadline is checked between all steps, and once more at the end. It cannot interrupt a
        step: reading one text, loading the model or encoding one batch.

        Raises:
            EmbeddingInputError: A text is empty or has too many tokens. No text is skipped, so
                there are no vectors for its window. Those of earlier windows were yielded already.
            EmbeddingError: The model failed.
            IndexingTimeoutError: No time is left. Vectors that are finished are not returned then.
        """
        deadline.check()
        source = iter(texts)
        while window := self._read_window(source, deadline):
            vectors = self._embed_window(window, deadline)
            # Without this, the texts would stay in memory while the next ones are read.
            del window
            vectors.reverse()
            while vectors:
                deadline.check()  # The caller may have needed time for the last vector.
                yield vectors.pop()

    def _read_window(self, source: Iterator[str], deadline: Deadline) -> list[_Input]:
        window: list[_Input] = []
        for position in range(WINDOW_SIZE):
            deadline.check()  # Also after counting the tokens of the text before.
            try:
                text = next(source)
            except StopIteration:
                break
            deadline.check()
            window.append(_Input(position, self._count_tokens(text, ""), text))
        deadline.check()
        return window

    def _embed_window(self, window: list[_Input], deadline: Deadline) -> list[Vector]:
        self._prepare()
        deadline.check()
        vectors: list[Vector] = [()] * len(window)
        # Sorting keeps the order of equal lengths, so the same texts always get the same batches.
        window = sorted(window, key=lambda item: item.tokens)
        for start in range(0, len(window), BATCH_SIZE):
            batch = window[start : start + BATCH_SIZE]
            deadline.check()
            results = self._encode_checked([item.text for item in batch])
            deadline.check()
            for item, vector in zip(batch, results, strict=True):
                vectors[item.position] = vector
        return vectors

    def _embed(self, text: str, instruction: str) -> Vector:
        self._count_tokens(text, instruction)
        return self._encode_checked([instruction + text])[0]

    def _count_tokens(self, text: str, instruction: str) -> int:
        """Return the tokens of a complete input, or raise an error if it cannot be embedded."""
        if not text.strip():
            raise EmbeddingInputError("The text is empty.")
        tokens = self._tokenizer.count_input(instruction + text)
        if tokens > MAX_TOKENS:
            raise EmbeddingInputError(
                f"The text is too long. It has {tokens} tokens, including "
                f"{'the instruction and ' if instruction else ''}the special tokens, and the "
                f"embedding model accepts {MAX_TOKENS}."
            )
        return tokens

    def _encode_checked(self, texts: Sequence[str]) -> list[Vector]:
        vectors = self._encode(texts)
        if len(vectors) != len(texts):
            raise EmbeddingError(
                f"The embedding model returned {len(vectors)} vectors for {len(texts)} texts."
            )
        for vector in vectors:
            self._check_vector(vector)
        return vectors

    def _check_vector(self, vector: Vector) -> None:
        if len(vector) != self.dimensions:
            raise EmbeddingError(
                f"The embedding model returned {len(vector)} instead of {self.dimensions} numbers."
            )
        # Also wrong for infinite numbers and for NaN, which is never close to anything.
        if not math.isclose(math.hypot(*vector), 1, rel_tol=0, abs_tol=LENGTH_TOLERANCE):
            raise EmbeddingError("The embedding model returned a vector that is not normalized.")
