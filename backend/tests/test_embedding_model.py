import math
import os
import subprocess
import sys
import tomllib
from collections.abc import Sequence
from pathlib import Path

import pytest
from fake_embeddings import FakeEmbeddingModel

from app.chunking.limits import MAX_TOKENS
from app.chunking.tokenizer import EmbeddingTokenizer
from app.embeddings.model import (
    DIMENSIONS,
    QUESTION_INSTRUCTION,
    EmbeddingError,
    EmbeddingInputError,
    EmbeddingModel,
    Vector,
)
from app.embeddings.model_files import BGE_SMALL, ModelFilesError
from app.embeddings.sentence_transformer import SentenceTransformerModel

BACKEND = Path(__file__).resolve().parents[1]
SPECIAL_TOKENS = 2


@pytest.fixture(scope="module")
def tokenizer() -> EmbeddingTokenizer:
    return EmbeddingTokenizer()


class BrokenModel(FakeEmbeddingModel):
    def __init__(self, vector: Vector) -> None:
        super().__init__()
        self._result = vector

    def _encode(self, texts: Sequence[str]) -> list[Vector]:
        return [self._result] * len(texts)


def words(count: int) -> str:
    """Text with exactly this number of tokens, without the special ones."""
    return " ".join(["word"] * count)


def test_fake_vectors_are_deterministic_and_normalized() -> None:
    first = FakeEmbeddingModel().embed_chunk("def f(): pass")

    assert first == FakeEmbeddingModel().embed_chunk("def f(): pass")
    assert first != FakeEmbeddingModel().embed_chunk("def g(): pass")
    assert len(first) == DIMENSIONS == 384
    assert math.hypot(*first) == pytest.approx(1)


def test_only_questions_get_the_instruction() -> None:
    model = FakeEmbeddingModel()

    chunk = model.embed_chunk("same text")
    question = model.embed_question("same text")

    assert model.inputs == ["same text", QUESTION_INSTRUCTION + "same text"]
    assert chunk != question


def test_chunk_limit_includes_the_special_tokens(tokenizer: EmbeddingTokenizer) -> None:
    model = FakeEmbeddingModel(tokenizer)
    longest = words(MAX_TOKENS - SPECIAL_TOKENS)
    assert tokenizer.count_input(longest) == 512

    model.embed_chunk(longest)
    with pytest.raises(EmbeddingInputError, match="513 tokens, including the special tokens"):
        model.embed_chunk(longest + " word")

    assert model.inputs == [longest]  # The text was neither cut nor passed on.


def test_question_limit_includes_the_instruction(tokenizer: EmbeddingTokenizer) -> None:
    model = FakeEmbeddingModel(tokenizer)
    instruction = tokenizer.count_input(QUESTION_INSTRUCTION) - SPECIAL_TOKENS
    longest = words(MAX_TOKENS - SPECIAL_TOKENS - instruction)
    assert instruction > 0

    model.embed_question(longest)
    with pytest.raises(EmbeddingInputError, match="513 tokens, including the instruction and"):
        model.embed_question(longest + " word")
    model.embed_chunk(longest + " word")

    assert model.inputs == [QUESTION_INSTRUCTION + longest, longest + " word"]


@pytest.mark.parametrize("text", ["", " \n\t"])
def test_empty_text_is_rejected(text: str) -> None:
    model = FakeEmbeddingModel()

    with pytest.raises(EmbeddingInputError, match="empty"):
        model.embed_chunk(text)
    with pytest.raises(EmbeddingInputError, match="empty"):
        model.embed_question(text)


def test_errors_do_not_repeat_the_text() -> None:
    with pytest.raises(EmbeddingInputError) as error:
        FakeEmbeddingModel().embed_question("secret " * 600)

    assert "secret" not in str(error.value)


@pytest.mark.parametrize(
    ("vector", "message"),
    [
        ((1.0,) + (0.0,) * 382, "383 instead of 384"),
        ((0.0,) * 384, "not normalized"),
        ((0.1,) * 384, "not normalized"),
        ((math.nan,) + (0.0,) * 383, "not normalized"),
        ((math.inf,) + (0.0,) * 383, "not normalized"),
    ],
)
def test_wrong_vectors_are_rejected(vector: Vector, message: str) -> None:
    with pytest.raises(EmbeddingError, match=message):
        BrokenModel(vector).embed_chunk("text")


def test_a_missing_model_is_reported_at_the_first_text(tmp_path: Path) -> None:
    model = SentenceTransformerModel(tmp_path)  # Creating it needs no files.

    assert model.version.revision == "5c38ec7c405ec4b44b94cc5a9bb96e735b38267a"
    for _ in range(2):  # A failure is not remembered.
        with pytest.raises(ModelFilesError, match=r"python -m app\.embeddings download"):
            model.embed_chunk("text")


def test_a_damaged_model_is_never_loaded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    directory = BGE_SMALL.directory(tmp_path)
    directory.mkdir(parents=True)
    for file in BGE_SMALL.files:
        (directory / file.name).parent.mkdir(exist_ok=True)
        (directory / file.name).write_bytes(b"")
    monkeypatch.setitem(sys.modules, "sentence_transformers", None)  # Importing it would fail.

    with pytest.raises(ModelFilesError, match="has the wrong content"):
        SentenceTransformerModel(tmp_path).embed_chunk("text")


@pytest.mark.parametrize("state", ["missing", "corrupted"])
def test_callers_of_the_interface_need_only_its_own_error(tmp_path: Path, state: str) -> None:
    if state == "corrupted":
        directory = BGE_SMALL.directory(tmp_path)
        directory.mkdir(parents=True)
        (directory / "config.json").write_bytes(b"{}")
    model: EmbeddingModel = SentenceTransformerModel(tmp_path)

    with pytest.raises(EmbeddingError, match=r"python -m app\.embeddings download"):
        model.embed_chunk("text")
    with pytest.raises(EmbeddingError, match=r"python -m app\.embeddings download"):
        model.embed_question("text")


def test_wrong_input_does_not_load_the_model(tmp_path: Path) -> None:
    with pytest.raises(EmbeddingInputError):
        SentenceTransformerModel(tmp_path).embed_chunk(words(MAX_TOKENS))


def test_ingestion_and_unused_models_do_not_import_pytorch() -> None:
    script = """
import sys
from pathlib import Path
import app.ingestion.__main__
import app.embeddings.__main__
from app.embeddings.sentence_transformer import SentenceTransformerModel
SentenceTransformerModel(Path("missing"))
print(sorted({"torch", "transformers", "sentence_transformers", "numpy"} & set(sys.modules)))
"""
    result = subprocess.run(
        [sys.executable, "-c", script],
        env=os.environ | {"PYTHONPATH": str(BACKEND)},
        capture_output=True,
        text=True,
        check=True,
    )

    assert result.stdout.strip() == "[]"


def test_lockfile_has_only_the_cpu_build_of_pytorch() -> None:
    packages = tomllib.loads((BACKEND / "uv.lock").read_text(encoding="utf-8"))["package"]

    gpu = [
        package["name"]
        for package in packages
        if any(word in package["name"] for word in ("nvidia", "cuda", "cupy", "triton"))
    ]
    sources = {package["source"]["registry"] for package in packages if package["name"] == "torch"}
    assert gpu == []
    assert sources == {"https://download.pytorch.org/whl/cpu"}
