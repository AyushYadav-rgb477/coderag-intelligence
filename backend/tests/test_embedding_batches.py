"""Tests of ``EmbeddingModel.embed_chunks`` with fake vectors."""

import math
import weakref
from collections.abc import Iterator, Sequence
from itertools import islice

import pytest
from fake_embeddings import FakeEmbeddingModel

from app.chunking.limits import MAX_TOKENS
from app.chunking.tokenizer import EmbeddingTokenizer
from app.embeddings.model import (
    BATCH_SIZE,
    WINDOW_SIZE,
    EmbeddingError,
    EmbeddingInputError,
    Vector,
)
from app.ingestion.deadline import Deadline, IndexingTimeoutError

TOKENIZER = EmbeddingTokenizer()


class ManualDeadline(Deadline):
    """Ends when a test says so, so that nothing depends on the speed of the computer."""

    def __init__(self) -> None:
        super().__init__(3600)

    def expire(self) -> None:
        self._end = 0


class RecordingModel(FakeEmbeddingModel):
    """Remembers its batches and can end the deadline while it loads or after a batch."""

    def __init__(
        self,
        deadline: ManualDeadline | None = None,
        expire_in_batch: int = 0,
        expire_while_loading: bool = False,
        tokenizer: EmbeddingTokenizer = TOKENIZER,
    ) -> None:
        super().__init__(tokenizer)
        self.batches: list[list[str]] = []
        self.loads = 0
        self._deadline = deadline or ManualDeadline()
        self._expire_in_batch = expire_in_batch
        self._expire_while_loading = expire_while_loading

    def _prepare(self) -> None:
        self.loads += 1
        if self._expire_while_loading:
            self._deadline.expire()

    def _encode(self, texts: Sequence[str]) -> list[Vector]:
        self.batches.append(list(texts))
        if len(self.batches) == self._expire_in_batch:
            self._deadline.expire()
        return super()._encode(texts)


class ChangedModel(FakeEmbeddingModel):
    """Changes the last vector of each batch, or leaves it out."""

    def __init__(self, changed: list[Vector]) -> None:
        super().__init__(TOKENIZER)
        self._changed = changed

    def _encode(self, texts: Sequence[str]) -> list[Vector]:
        return super()._encode(texts)[:-1] + self._changed


def texts_of(count: int) -> list[str]:
    """Different texts whose lengths are mixed and often equal."""
    return [f"t{number} " + "word " * (number * 7 % 20) for number in range(count)]


def expected(texts: Sequence[str]) -> list[Vector]:
    return [FakeEmbeddingModel(TOKENIZER).embed_chunk(text) for text in texts]


def test_the_sizes_are_the_measured_ones() -> None:
    assert (BATCH_SIZE, WINDOW_SIZE) == (8, 64)


@pytest.mark.parametrize(
    "count", [0, 1, 7, 8, 9, 15, 16, 17, 63, 64, 65, 71, 72, 73, 127, 128, 129]
)
def test_order_and_batches_at_every_boundary(count: int) -> None:
    texts = texts_of(count)
    model = RecordingModel()

    vectors = list(model.embed_chunks(iter(texts), ManualDeadline()))

    assert vectors == expected(texts)
    windows = [texts[start : start + 64] for start in range(0, count, 64)]
    sizes = [
        min(8, len(window) - start) for window in windows for start in range(0, len(window), 8)
    ]
    assert [len(batch) for batch in model.batches] == sizes
    # A batch never has texts of two windows, and the lengths grow inside each window.
    encoded = [text for batch in model.batches for text in batch]
    for number, window in enumerate(windows):
        part = encoded[number * 64 : (number + 1) * 64]
        assert part == sorted(window, key=TOKENIZER.count_input)


@pytest.mark.parametrize("count", [9, 64, 65])
def test_duplicate_texts_keep_their_places(count: int) -> None:
    texts = [["same", "a much longer text than the others", "other"][n % 3] for n in range(count)]
    model = RecordingModel()

    assert list(model.embed_chunks(texts, ManualDeadline())) == expected(texts)
    assert sum(map(len, model.batches)) == count  # None of them was left out.


def test_texts_of_equal_length_keep_their_order() -> None:
    texts = [f"{letter} word" for letter in "zyxwvutsrqponmlkjihgfedcba"]
    assert len({TOKENIZER.count_input(text) for text in texts}) == 1
    model = RecordingModel()

    assert list(model.embed_chunks(texts, ManualDeadline())) == expected(texts)
    assert [text for batch in model.batches for text in batch] == texts


def test_no_texts_do_not_load_the_model() -> None:
    model = RecordingModel()

    assert list(model.embed_chunks([], ManualDeadline())) == []
    assert model.loads == 0


def test_only_one_window_is_read_ahead() -> None:
    read = 0

    def source() -> Iterator[str]:
        nonlocal read
        for text in texts_of(200):
            read += 1
            yield text

    vectors = RecordingModel().embed_chunks(source(), ManualDeadline())
    assert read == 0
    for taken in range(1, 201):
        next(vectors)
        assert read == min(math.ceil(taken / 64) * 64, 200)


class WatchedText(str):
    """Text that a weak reference can point to."""


class WatchedVector(tuple[float, ...]):
    """A vector that counts how many of them exist."""

    alive = 0

    def __new__(cls, values: Vector) -> "WatchedVector":
        cls.alive += 1
        return super().__new__(cls, values)

    def __del__(self) -> None:
        type(self).alive -= 1


class ForgetfulModel(FakeEmbeddingModel):
    def _encode(self, texts: Sequence[str]) -> list[Vector]:
        return [WatchedVector(self._vector(text)) for text in texts]


def test_a_finished_window_is_released_before_the_next_one_is_read() -> None:
    references: list[weakref.ref[WatchedText]] = []
    alive_at_start: list[tuple[int, int]] = []

    def source() -> Iterator[str]:
        for number in range(192):
            if number % 64 == 0:
                texts = sum(reference() is not None for reference in references)
                alive_at_start.append((texts, WatchedVector.alive))
            text = WatchedText(f"text {number}")
            references.append(weakref.ref(text))
            yield text
            del text

    for vector in ForgetfulModel(TOKENIZER).embed_chunks(source(), ManualDeadline()):
        del vector

    # The generator that made the last text has released it, too.
    assert alive_at_start == [(0, 0)] * 3


@pytest.mark.parametrize("read_before_end", [1, 5, 64, 70])
def test_deadline_while_texts_are_collected(read_before_end: int) -> None:
    deadline = ManualDeadline()
    model = RecordingModel(deadline)
    read = []

    def source() -> Iterator[str]:
        for number, text in enumerate(texts_of(100), start=1):
            read.append(text)
            if number == read_before_end:
                deadline.expire()
            yield text

    vectors = model.embed_chunks(source(), deadline)
    complete_windows = (read_before_end - 1) // 64
    assert len(list(islice(vectors, complete_windows * 64))) == complete_windows * 64
    with pytest.raises(IndexingTimeoutError):
        next(vectors)

    assert len(read) == read_before_end  # No further text was read.
    assert len(model.batches) == complete_windows * 8


def test_deadline_between_two_windows_reads_no_further_text() -> None:
    deadline = ManualDeadline()
    texts = texts_of(65)
    source = iter(texts)
    vectors = RecordingModel(deadline).embed_chunks(source, deadline)
    assert list(islice(vectors, 64)) == expected(texts[:64])

    deadline.expire()

    with pytest.raises(IndexingTimeoutError):
        next(vectors)
    assert list(source) == texts[64:]


@pytest.mark.parametrize("counted_before_end", [1, 2, 64])
def test_deadline_while_tokens_are_counted(counted_before_end: int) -> None:
    deadline = ManualDeadline()
    counted = []

    class SlowTokenizer(EmbeddingTokenizer):
        def count_input(self, text: str) -> int:
            counted.append(text)
            if len(counted) == counted_before_end:
                deadline.expire()
            return super().count_input(text)

    texts = texts_of(65)
    source = iter(texts)
    model = RecordingModel(deadline, tokenizer=SlowTokenizer())

    with pytest.raises(IndexingTimeoutError):
        next(model.embed_chunks(source, deadline))
    assert list(source) == texts[counted_before_end:]
    assert (model.loads, model.batches) == (0, [])


@pytest.mark.parametrize("count", [0, 3])
def test_deadline_when_the_source_ends(count: int) -> None:
    deadline = ManualDeadline()
    model = RecordingModel(deadline)

    def source() -> Iterator[str]:
        yield from texts_of(count)
        deadline.expire()

    with pytest.raises(IndexingTimeoutError):
        list(model.embed_chunks(source(), deadline))
    assert model.loads == 0


def test_deadline_after_loading_the_model() -> None:
    deadline = ManualDeadline()
    model = RecordingModel(deadline, expire_while_loading=True)

    with pytest.raises(IndexingTimeoutError):
        next(model.embed_chunks(["text"], deadline))
    assert (model.loads, model.batches) == (1, [])


@pytest.mark.parametrize("batch", [1, 2, 3])
def test_deadline_in_any_batch_also_the_last_one(batch: int) -> None:
    """The last batch has no batch after it that could notice the end."""
    deadline = ManualDeadline()
    model = RecordingModel(deadline, expire_in_batch=batch)

    with pytest.raises(IndexingTimeoutError):
        next(model.embed_chunks(texts_of(17), deadline))  # Three batches: 8, 8 and 1.
    assert len(model.batches) == batch


def test_deadline_in_the_last_batch_of_a_single_text() -> None:
    deadline = ManualDeadline()

    with pytest.raises(IndexingTimeoutError):
        list(RecordingModel(deadline, expire_in_batch=1).embed_chunks(["text"], deadline))


@pytest.mark.parametrize("taken", [1, 2, 3])
def test_deadline_while_the_caller_uses_the_vectors(taken: int) -> None:
    """Also after the last vector, so a complete result always means that there was time left."""
    deadline = ManualDeadline()
    vectors = RecordingModel(deadline).embed_chunks(texts_of(3), deadline)
    assert len(list(islice(vectors, taken))) == taken

    deadline.expire()

    with pytest.raises(IndexingTimeoutError):
        next(vectors)


def test_an_expired_deadline_reads_nothing() -> None:
    source = iter(["text"])

    with pytest.raises(IndexingTimeoutError):
        next(RecordingModel().embed_chunks(source, Deadline(0)))
    assert list(source) == ["text"]


@pytest.mark.parametrize("position", [0, 7, 8, 63, 64, 70])
@pytest.mark.parametrize(
    ("wrong", "message"), [(" \n", "empty"), ("word " * (MAX_TOKENS - 1), "513 tokens")]
)
def test_a_wrong_text_is_never_skipped_or_cut(position: int, wrong: str, message: str) -> None:
    texts = texts_of(80)
    texts[position] = wrong
    model = RecordingModel()
    vectors = model.embed_chunks(texts, ManualDeadline())
    before = position // 64 * 64

    assert list(islice(vectors, before)) == expected(texts[:before])
    with pytest.raises(EmbeddingInputError, match=message):
        next(vectors)
    assert sum(map(len, model.batches)) == before
    assert list(vectors) == []


def test_the_longest_texts_are_accepted() -> None:
    texts = [f"word{n % 10} " + "word " * (MAX_TOKENS - 4) for n in range(9)]
    assert {TOKENIZER.count_input(text) for text in texts} == {MAX_TOKENS}

    assert list(RecordingModel().embed_chunks(texts, ManualDeadline())) == expected(texts)


GOOD = (1.0,) + (0.0,) * 383


@pytest.mark.parametrize(
    ("changed", "message"),
    [
        ([], r"7 vectors for 8 texts"),
        ([GOOD, GOOD], r"9 vectors for 8 texts"),
        ([GOOD[:-1]], "383 instead of 384"),
        ([(0.5, *GOOD[1:])], "not normalized"),
        ([(math.nan, *GOOD[1:])], "not normalized"),
        ([(math.inf, *GOOD[1:])], "not normalized"),
        ([(-math.inf, *GOOD[1:])], "not normalized"),
    ],
)
def test_one_wrong_vector_rejects_the_window(changed: list[Vector], message: str) -> None:
    vectors = ChangedModel(changed).embed_chunks(texts_of(8), ManualDeadline())

    with pytest.raises(EmbeddingError, match=message):
        next(vectors)
