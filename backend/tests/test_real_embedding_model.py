"""Tests with the real embedding model. CI does not have it, so run them on your own computer.

They use the model in the data folder of the application and never download it.
"""

import math
import socket
from collections.abc import Iterator
from pathlib import Path

import pytest
from chunk_helpers import chunks, text_chunks

from app.chunking.chunks import embedding_text
from app.chunking.limits import MAX_TOKENS
from app.chunking.tokenizer import EmbeddingTokenizer
from app.config import Settings
from app.embeddings.model import QUESTION_INSTRUCTION, EmbeddingInputError, Vector
from app.embeddings.model_files import BGE_SMALL, check_model
from app.embeddings.sentence_transformer import TOKENIZER_SAMPLE, SentenceTransformerModel

pytestmark = pytest.mark.real_model

BACKEND = Path(__file__).resolve().parents[1]
TEXTS = [
    "x",
    TOKENIZER_SAMPLE,
    "a" * 100,
    "a" * 101,
    "Größe naïve Straße ﬁ Å",
    "東京 서울 Москва العربية \U0001f469\u200d\U0001f4bb",
    "[CLS] [SEP] [PAD] [MASK] [UNK] [sep]",
    "tabs\tand\r\nlines\u2028and\u00a0spaces\u200b and \x00 \x07 \ufffd",
    "path/to/file.py\n\ndef __init__(self, *args: int) -> None: ...",
    r"\xff \\ '''",
]


@pytest.fixture(scope="module")
def data_dir() -> Path:

    path = Settings().data_dir
    if not BGE_SMALL.directory(path).exists():
        pytest.skip("The model is not downloaded. See the README.")
    return path


@pytest.fixture(scope="module")
def model(data_dir: Path) -> Iterator[SentenceTransformerModel]:
    """The loaded model. Every attempt to use the network fails."""

    def refuse(*arguments: object) -> None:
        raise AssertionError("The model tried to use the network.")

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(socket.socket, "connect", refuse)
        patch.setattr(socket.socket, "connect_ex", refuse)
        patch.setattr(socket, "getaddrinfo", refuse)
        model = SentenceTransformerModel(data_dir)
        model.embed_chunk("load")
        yield model


def similarity(first: Vector, second: Vector) -> float:
    return math.sumprod(first, second)


def model_ids(model: SentenceTransformerModel, text: str) -> list[int]:
    """The tokens that the model really gets, with its limit switched on."""
    assert model._loaded is not None
    return model._loaded.preprocess([text])["input_ids"][0].tolist()


def test_vectors_are_normalized_and_repeatable(model: SentenceTransformerModel) -> None:
    vector = model.embed_chunk("def add(a, b): return a + b")

    assert len(vector) == 384
    assert math.hypot(*vector) == pytest.approx(1, abs=1e-6)
    assert model.embed_chunk("def add(a, b): return a + b") == vector


@pytest.mark.parametrize("text", TEXTS)
def test_vector_is_the_normalized_first_token(
    model: SentenceTransformerModel, data_dir: Path, text: str
) -> None:
    """Calculates the vector without the pooling and normalization of Sentence Transformers."""
    import torch
    from transformers import BertModel

    bert = BertModel.from_pretrained(
        check_model(BGE_SMALL, data_dir), local_files_only=True, use_safetensors=True
    )
    ids = torch.tensor([EmbeddingTokenizer().input_ids(text)])
    with torch.inference_mode():
        first = bert(input_ids=ids).last_hidden_state[0, 0]
    expected = (first / first.norm()).tolist()

    assert model.embed_chunk(text) == pytest.approx(expected, abs=1e-5)


@pytest.mark.parametrize("text", TEXTS)
def test_token_ids_are_the_same_for_unusual_texts(
    model: SentenceTransformerModel, text: str
) -> None:
    assert model_ids(model, text) == EmbeddingTokenizer().input_ids(text)


def test_token_ids_are_the_same_for_the_chunks_of_this_project(
    model: SentenceTransformerModel,
) -> None:
    tokenizer = EmbeddingTokenizer()
    count = 0
    for path in sorted([*BACKEND.glob("app/**/*.py"), *BACKEND.glob("tests/*.py")]):
        source = path.read_bytes()
        for chunk in [*chunks(source), *text_chunks(source)]:
            text = embedding_text(chunk, source)
            ids = tokenizer.input_ids(text)
            assert model_ids(model, text) == ids
            assert len(ids) == chunk.token_count
            count += 1
    assert count > 500


def test_the_longest_input_reaches_the_model_completely(model: SentenceTransformerModel) -> None:
    tokenizer = EmbeddingTokenizer()
    instruction = tokenizer.count_input(QUESTION_INSTRUCTION) - 2
    question = " ".join(["word"] * (MAX_TOKENS - 2 - instruction))
    complete = QUESTION_INSTRUCTION + question

    assert model_ids(model, complete) == tokenizer.input_ids(complete)
    assert len(model_ids(model, complete)) == MAX_TOKENS
    # The model itself would cut off one more word without an error.
    assert len(model_ids(model, complete + " word")) == MAX_TOKENS
    model.embed_question(question)
    with pytest.raises(EmbeddingInputError, match="513 tokens"):
        model.embed_question(question + " word")


def test_the_instruction_changes_only_questions(model: SentenceTransformerModel) -> None:
    text = "How is a repository URL checked?"

    assert model.embed_question(text) == model.embed_chunk(QUESTION_INSTRUCTION + text)
    assert model.embed_question(text) != model.embed_chunk(text)


def test_a_question_is_closer_to_its_answer(model: SentenceTransformerModel) -> None:
    """Shows that the weights are used. It says nothing about the quality of a search."""
    question = model.embed_question("How do I add two numbers?")
    answer = model.embed_chunk("def add(a, b):\n    return a + b")
    other = model.embed_chunk("def close_file(handle):\n    handle.close()")

    assert similarity(question, answer) > similarity(question, other)


def test_the_model_is_loaded_once(data_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    loads = []
    load = SentenceTransformerModel._load

    def counted(self: SentenceTransformerModel) -> object:
        loads.append(self)
        return load(self)

    monkeypatch.setattr(SentenceTransformerModel, "_load", counted)
    model = SentenceTransformerModel(data_dir)
    assert loads == []

    model.embed_chunk("first")
    model.embed_question("second")

    assert len(loads) == 1


def test_only_checked_settings_are_loaded(model: SentenceTransformerModel) -> None:
    import torch

    assert model._loaded is not None
    parameters = list(model._loaded.parameters())
    assert {parameter.device.type for parameter in parameters} == {"cpu"}
    assert {parameter.dtype for parameter in parameters} == {torch.float32}
    assert not model._loaded.training
