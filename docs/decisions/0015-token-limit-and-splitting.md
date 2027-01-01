# ADR 0015: Token limit and splitting of chunks

- **Status:** Accepted
- **Date:** 2027-01-01

## Context

The embedding model `BAAI/bge-small-en-v1.5` accepts 512 tokens, including two special tokens. It
cuts off everything after that without an error. [ADR 0007](0007-chunking-and-identity.md) decides
that larger code is split, and [ADR 0014](0014-chunk-spans-and-hashes.md) defines chunks that can
still be too large.

This record adds the limit. It replaces these parts of ADR 0014: the chunker version, the part number
that is always 1 (point 10), and the rejection of files that could not be parsed (point 16). Points 8
and 12 get the additions below.

## Decision

### Tokenizer

1. `tokenizer.json` of the model is part of this repository, with its licenses, its revision and its
   SHA-256. See its [README](../../backend/app/chunking/bge_tokenizer/README.md). Nothing is
   downloaded. Another file is rejected.
2. The package is `tokenizers==0.23.3`. Version 1.0 exists, but the current `transformers`, which M3
   needs, requires a version below 0.24.
3. Truncation and padding are switched off in the code, whatever the file says.

### Limits

| Value | Number | Meaning |
|---|---|---|
| Hard limit | 512 tokens | What the model accepts, with header and special tokens |
| `CODERAG_CHUNK_TARGET_TOKENS` | 384, from 64 to 512 | What one embedding input may have |
| Header | Half of the target | So there is always room for code |
| Statement boundaries | 50,000 in one file | What the parser process sends at most |

4. **384 is an experimental default.** It leaves 128 tokens for a question during reranking, but the
   reranker has another tokenizer. M4 evaluates the value with it.
5. The finished text of every chunk is counted once more, with its special tokens. This count does
   not use the sums from splitting. A text above the target is an error and is never cut off.

### Where code is split

6. Code that fits is not split. Otherwise each part gets as much as possible, and ends at the last
   statement that fits. If there is none, it ends at a line. Only a line that is too long alone is
   split inside, between words, and a word only if it is too long alone.
7. Good places are lines where a statement or a clause such as `else` starts, and the start of each
   span of a class or module. The first statement of a block stays with the line above it, and a
   comment stays with the statement below it. A second statement in the same line, as in `a; b`, is
   no good place, so a very long line of this kind is split between words.
8. A character of UTF-8 and the text of an invalid byte, such as `\xff`, are never split.
9. **The parts contain exactly the bytes of the chunk**, without loss, duplicates or overlaps. So the
   part before a cut can end with white space.
10. Every part has the header, kind, name and occurrence of its symbol. Its part number starts at 1
    and is in its identity. `split_place` records how a part was separated from the one before.
11. Every part is mapped to its definition. A nested definition is mapped to all parts that contain
    some of its code.

### Statement boundaries from the parser process

12. Only the syntax tree knows statements, so the parser process sends the first byte of each good
    line. Reading them stops at the first wrong entry and at more than 50,000, so a wrong answer gives
    one error and not one for each entry. Then the application checks that they are in order and
    start a line of the file. The other lists got the first check later, in
    [ADR 0016](0016-checking-parser-answers.md).
13. With more than 50,000, or if the complete response would exceed its existing limit of 2 MiB, they
    are left out. All symbols are kept. `ParseReport.statement_starts` is then `None`, and the file is
    split at lines.

### Header

14. If the header has more than half of the target, its path becomes `…` and the longest end that
    fits. If this is not enough, the same happens to the symbol name.
15. This changes only the embedding text. The chunk keeps the complete path and name, and the identity
    uses them. `Chunk.header` has the text that was used, so a shorter one can be recognized. The
    embedding input hash is the hash of the final text.
16. The complete header, with its labels and separators, may also not have more characters than its
    allowed tokens times 100, the longest word that the tokenizer knows. That is 3,200 characters for a
    target of 64, and 19,200 for 384. The owner approved this. Without it, a path of 1 MB with one long
    word has few tokens, and all chunks of the file would repeat it.

### Files without symbols

17. Files in other languages and files that could not be parsed get chunks of the kind `text`, which
    are split at lines. The reason is in the parse report.

### Chunker version

18. `CHUNKER_VERSION` is now 2. Chunks also depend on the target, so issue 32 must store both.

## Measurements

Made on the laptop of ADR 0012 with Python 3.12, the commits named there, all `.py` files up to 1 MB
and a target of 384. For Django and CPython, four processes ran at the same time, and the times are
their sum.

| Repository | Files | Symbols | Split | Chunks | Median tokens | Parsing | Chunking |
|---|---|---|---|---|---|---|---|
| Flask | 83 | 1,007 | 113 | 1,170 | 150 | 0.3 s | 0.9 s |
| FastAPI | 1,257 | 7,192 | 657 | 9,036 | 125 | 2.5 s | 7.9 s |
| Django | 2,943 | 41,869 | 2,947 | 46,724 | about 130 | 12.7 s | 37 s |
| CPython | 2,387 | 79,019 | 8,138 | 95,429 | about 146 | 26 s | 79 s |

"Symbols" are the chunks without splitting, including module chunks.

- No input was above the target. In all 6,670 files, the parts had exactly the bytes of the chunks
  without splitting, and all identities were different.
- Of 23,272 cuts, 17,751 were at statements, 5,515 at lines and 6 inside a line.
- 15 % of the chunks have less than 64 tokens. Most are small functions.
- No header was shortened. No file had more than 5,204 good places.
- In a sample, about 0.004 % of the tokens were unknown to the model.

Highest memory for the same files, with a new application and a new parser process for each
repository. They processed the files one after another, as the ingestion reads them:

| Repository | Application, start | Application, highest | Parser, start | Parser, highest |
|---|---|---|---|---|
| Flask | 45 MB | 50 MB | 30 MB | 33 MB |
| FastAPI | 45 MB | 59 MB | 30 MB | 39 MB |
| Django | 46 MB | 63 MB | 30 MB | 45 MB |
| CPython | 45 MB | 72 MB | 30 MB | 53 MB |

- This is the peak working set in Windows, the highest value of four runs, with `ParserProcess`. It includes
  Python and its packages. "Start" is the value after one tiny file.
- Two `.py` files of CPython are symbolic links. The ingestion skips them, so they are left out here,
  but not in the table above. The other files gave the same number of chunks as before.
- **The chunks of a file were released before the next file.** Keeping or storing them needs more,
  which issue 32 must measure. Git and the database are not included.

Hostile files of 1 MB, in the application process:

| File | Chunks | Chunking | Highest memory |
|---|---|---|---|
| Words with 96 unusual letters | 3,604 | 35 s | 83 MB |
| Invalid bytes | 8,389 | 25 s | 167 MB |
| One line of `a=1;` or brackets | 2,789 | 9 s | 144 MB |
| 524,288 lines of `a` | 1,395 | 3.5 s | 60 MB |
| One word of Korean characters | 1 | 1.9 s | 183 MB |
| 10,000 functions and a path of 1 MB | 10,000 | 3.1 s | 101 MB |

The process needs about 57 MB before. Long lines are tokenized in windows. Without them, the invalid
bytes needed 1,144 MB. The ingestion skips files with invalid bytes, so the second row cannot happen
there. No new time limit was added. Issue 32 must include the time of chunking when it evaluates the
existing ones.

With the real limits, 9,901 definitions and 49,899 statements gave a response of 1.98 MB. So the
second rule of point 13 is only a safety net, and its test uses a smaller limit.

## Alternatives

- **Downloading the tokenizer:** keeps 711 KB out of the repository, but tests and the first start
  would need a network.
- **Counting characters:** simple, but one token can be a whole word or a single character.
- **Splitting in the parser process:** it would need the tokenizer and the header, and the application
  would have to check much more of its answer.
- **Python's `ast` or `tokenize` in the application:** they run native code on hostile input, and
  reject files with errors.
- **Overlapping parts:** can help retrieval, but the same bytes would be stored and cited twice. M4 can
  compare it.
- **Failing a file with too many statements:** loses its symbols for a detail of splitting.

## Consequences

- A change inside a large function can move all cuts after it, so the later parts need new
  embeddings.
- Changing the target changes chunks without a new chunker version. The identity of a part can then
  belong to other code, which its hashes show.
- The last part of a symbol can be very small.
- A word with more than 100 characters, such as an encoded picture, becomes one unknown token. It is
  in the text, but the model cannot see what it says.
- Source text such as `[SEP]` is one special token for the model. The count is still right.
- `tokenizers` installs `huggingface-hub` and its packages. The application does not import them.
- M3 must load the model at the same revision, and must check that its own tokenizer gives the same
  counts.
