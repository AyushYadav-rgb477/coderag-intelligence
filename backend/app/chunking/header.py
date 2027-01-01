"""The header of an embedding input, which says where the code comes from.

A path or a name can be longer than everything that the model accepts. Then only the header gets
shorter. The path and the name of the chunk, and its identity, stay complete.
"""

from bisect import bisect_left
from dataclasses import dataclass

from app.chunking.tokenizer import MAX_WORD_CHARACTERS, EmbeddingTokenizer

# Stands for the removed start. The end of a path or a name says more than its start.
ELLIPSIS = "\N{HORIZONTAL ELLIPSIS}"


@dataclass(frozen=True, slots=True)
class Header:
    path: str
    symbol: str  # Empty for code without a symbol.

    @property
    def text(self) -> str:
        symbol = f"Symbol: {self.symbol}\n" if self.symbol else ""
        return f"File: {self.path}\n{symbol}\n"


class HeaderBuilder:
    """Creates the headers of one file. The path is tokenized only once, because it can be long."""

    def __init__(self, path: str, max_tokens: int, tokenizer: EmbeddingTokenizer) -> None:
        self._max_tokens = max_tokens
        self._tokenizer = tokenizer
        self._path = _Shortener(path, max_tokens, tokenizer)
        with_symbol = Header("", ELLIPSIS).text.replace(ELLIPSIS, "")
        self._label_tokens = tokenizer.count_each([Header("", "").text, with_symbol])

    def build(self, symbol: str) -> tuple[Header, int]:
        """Return a header and its tokens. First the path gets shorter, then the symbol."""
        labels = self._label_tokens[bool(symbol)]
        name = _Shortener(symbol, self._max_tokens, self._tokenizer)
        # At least the ellipsis of the path must fit.
        short_symbol, symbol_tokens = name.shorten(self._max_tokens - labels - 1)
        path, path_tokens = self._path.shorten(self._max_tokens - labels - symbol_tokens)
        return Header(path, short_symbol), labels + symbol_tokens + path_tokens


class _Shortener:
    """Finds the longest end of a text that fits.

    Some characters give no tokens, and a word of any length can be one token. So the text may also
    not have more characters than its tokens can stand for. Without this, a hostile path of 1 MB
    would be repeated in every chunk.
    """

    def __init__(self, text: str, max_tokens: int, tokenizer: EmbeddingTokenizer) -> None:
        self._text = text
        tail_start = max(0, len(text) - max_tokens * MAX_WORD_CHARACTERS)
        words = list(tokenizer.words(text[tail_start:]))
        self._is_too_long = tail_start > 0
        if self._is_too_long:
            del words[:1]  # Its start can be missing.
        self._starts = [tail_start + word.start for word in words]
        # The tokens from each word to the end. They are negative, because bisect needs rising
        # values.
        self._costs = [-sum(word.tokens for word in words)]
        for word in words:
            self._costs.append(self._costs[-1] + word.tokens)
        self._ends: dict[int, str] = {}

    def shorten(self, max_tokens: int) -> tuple[str, int]:
        """Return the text, or an ellipsis and its end, and the number of tokens."""
        if not self._is_too_long and -self._costs[0] <= max_tokens:
            return self._text, -self._costs[0]
        index = bisect_left(self._costs, 1 - max_tokens)
        if index not in self._ends:
            end = self._text[self._starts[index] :] if index < len(self._starts) else ""
            self._ends[index] = ELLIPSIS + end
        return self._ends[index], 1 - self._costs[index]
