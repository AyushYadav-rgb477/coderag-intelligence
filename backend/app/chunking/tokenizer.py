"""The tokenizer of the embedding model ``BAAI/bge-small-en-v1.5``.

Its file is part of this repository, so nothing is downloaded. ``bge_tokenizer/README.md`` has its
origin and licenses.
"""

import hashlib
from collections.abc import Iterator, Sequence
from itertools import pairwise
from pathlib import Path
from typing import NamedTuple

from tokenizers import Encoding, Tokenizer

TOKENIZER_FILE = Path(__file__).parent / "bge_tokenizer" / "tokenizer.json"
TOKENIZER_SHA256 = "d241a60d5e8f04cc1b2b3e9ef7a4921b27bf526d9f6050ab90f9267a1f9e5c66"

# ``[CLS]`` before the text and ``[SEP]`` after it.
SPECIAL_TOKENS = 2

# The tokenizer replaces a longer word with one unknown token.
MAX_WORD_CHARACTERS = 100

CONTINUED_WORD = "##"

# A text such as "[MASK]" in the source is one token.
LONGEST_SPECIAL_TOKEN = len("[MASK]")

# How much text is tokenized at once. It does not change the result.
WINDOW_CHARACTERS = 50_000


class TokenizerFileError(Exception):
    """The tokenizer file is not the expected one, so its counts could be wrong."""


class Word(NamedTuple):
    """Tokens that depend on each other. A text can be split before a word without other changes."""

    start: int  # The position of its first character.
    tokens: int


class EmbeddingTokenizer:
    """Counts tokens exactly like the embedding model."""

    def __init__(self, file: Path = TOKENIZER_FILE) -> None:
        content = file.read_bytes()
        if hashlib.sha256(content).hexdigest() != TOKENIZER_SHA256:
            raise TokenizerFileError("The tokenizer file does not have the expected SHA-256.")
        self._tokenizer = Tokenizer.from_str(content.decode())
        # A tokenizer file can switch these on. Both would make a wrong count look right.
        self._tokenizer.no_truncation()
        self._tokenizer.no_padding()

    def count_input(self, text: str) -> int:
        """Return the tokens of a complete embedding input, with the special tokens."""
        return len(self._tokenizer.encode(text, add_special_tokens=True))

    def input_ids(self, text: str) -> list[int]:
        """Return the token IDs of a complete embedding input, with the special tokens."""
        return self._tokenizer.encode(text, add_special_tokens=True).ids

    def count_each(self, texts: Sequence[str]) -> list[int]:
        """Return the tokens of each text, without special tokens."""
        short = [text for text in texts if len(text) <= WINDOW_CHARACTERS]
        encodings = self._tokenizer.encode_batch_fast(short, add_special_tokens=False)
        counts = (len(encoding) for encoding in encodings)
        return [
            next(counts)
            if len(text) <= WINDOW_CHARACTERS
            else sum(word.tokens for word in self.words(text))
            for text in texts
        ]

    def token_starts(self, text: str) -> list[int]:
        """Return the position of the first character of each token."""
        return [start for start, _ in self._encode(text).offsets]

    def words(self, text: str) -> Iterator[Word]:
        """Yield the words of a text. Each punctuation mark is a word too.

        Tokens need much more memory than text, so a long text is processed in windows. A word that
        could continue after its window is read again with the next one.
        """
        start = 0
        size = WINDOW_CHARACTERS
        while start < len(text):
            window = text[start : start + size]
            words = self._words_of_window(window)
            if start + size < len(text):
                safe_end = len(window) - LONGEST_SPECIAL_TOKEN
                while words and words[-1].start + 1 > safe_end:
                    words.pop()
                last = words.pop() if words else None
                if last is None or last.start == 0:
                    size *= 2  # One word, or characters without tokens, can fill the window.
                    continue
                following = last.start
            else:
                following = len(window)
            for word in words:
                yield Word(start + word.start, word.tokens)
            start += following
            size = WINDOW_CHARACTERS

    def _words_of_window(self, text: str) -> list[Word]:
        encoding = self._encode(text)
        offsets = encoding.offsets
        firsts = [
            index
            for index, token in enumerate(encoding.tokens)
            if not token.startswith(CONTINUED_WORD)
            and (index == 0 or offsets[index - 1][0] < offsets[index][0])
        ]
        return [
            Word(offsets[first][0], following - first)
            for first, following in pairwise([*firsts, len(offsets)])
        ]

    def _encode(self, text: str) -> Encoding:
        return self._tokenizer.encode(text, add_special_tokens=False)
