"""The embedding model, run with Sentence Transformers on the CPU.

PyTorch needs seconds to import and hundreds of megabytes of memory. It is imported only when the
first text is embedded, so commands that need no vectors stay fast.
"""

from collections.abc import Sequence
from pathlib import Path
from threading import Lock
from typing import TYPE_CHECKING

from app.chunking.limits import MAX_TOKENS
from app.chunking.tokenizer import EmbeddingTokenizer
from app.embeddings.model import EmbeddingError, EmbeddingModel, EmbeddingVersion, Vector
from app.embeddings.model_files import BGE_SMALL, check_model

if TYPE_CHECKING:
    from sentence_transformers import SentenceTransformer

# Capital letters, an accent, a special token in the text, an unknown word and other alphabets.
TOKENIZER_SAMPLE = "def Größe(x_1): return '[SEP]' != \"naïve\"  # 東京 \U0001f600 " + "a" * 101


class SentenceTransformerModel(EmbeddingModel):
    """``BAAI/bge-small-en-v1.5``. It is loaded once, for the first text. Threads can share it."""

    def __init__(self, data_dir: Path, tokenizer: EmbeddingTokenizer | None = None) -> None:
        super().__init__(tokenizer or EmbeddingTokenizer())
        self._data_dir = data_dir
        self._loaded: SentenceTransformer | None = None
        self._lock = Lock()

    @property
    def version(self) -> EmbeddingVersion:
        """The name and the exact revision of the model."""
        return EmbeddingVersion(BGE_SMALL.name, BGE_SMALL.revision)

    def _prepare(self) -> None:
        with self._lock:
            self._model()

    def _encode(self, texts: Sequence[str]) -> list[Vector]:
        with self._lock:
            values = self._model().encode(
                list(texts), batch_size=len(texts), show_progress_bar=False, convert_to_numpy=True
            )
        return [tuple(vector) for vector in values.tolist()]

    def _model(self) -> "SentenceTransformer":
        """Return the loaded model. The caller must hold the lock."""
        if self._loaded is None:
            self._loaded = self._load()
        return self._loaded

    def _load(self) -> "SentenceTransformer":
        """Load the model from checked files, without a network.

        Raises:
            ModelFilesError: The model is missing or damaged.
            EmbeddingError: It was loaded, but does not work as this application expects.
        """
        directory = check_model(BGE_SMALL, self._data_dir)

        from sentence_transformers import SentenceTransformer
        from sentence_transformers.sentence_transformer.modules import (
            Normalize,
            Pooling,
            Transformer,
        )

        model = SentenceTransformer(
            str(directory),
            device="cpu",
            local_files_only=True,
            trust_remote_code=False,
            model_kwargs={"use_safetensors": True},
        )
        steps = list(model)
        if (
            [type(step) for step in steps] != [Transformer, Pooling, Normalize]
            or steps[1].pooling_mode != "cls"
            or model.max_seq_length != MAX_TOKENS
        ):
            raise EmbeddingError("The embedding model was not loaded with its own settings.")
        # It builds its own tokenizer, and another result would make every count wrong.
        own = model.tokenizer(TOKENIZER_SAMPLE)["input_ids"]
        if own != self._tokenizer.input_ids(TOKENIZER_SAMPLE):
            raise EmbeddingError("The tokenizer of the embedding model gives other tokens.")
        return model
