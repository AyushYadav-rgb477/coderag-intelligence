# ADR 0007: Chunking and stable chunk identity

- **Status:** Accepted. The content hash, and point 1 for functions inside other functions, are
  superseded by [ADR 0014](0014-chunk-spans-and-hashes.md)
- **Date:** 2026-12-28

## Context

Retrieval quality and exact citations depend on chunks. The embedding model accepts at most 512
tokens, including its two special tokens, and longer input is cut off without an error. The
reranker also has a limit of 512 tokens, shared between the question and the chunk.

Incremental indexing needs to know which chunks are unchanged between two commits.

## Decision

### Chunking

1. Chunks follow the syntax tree. A function or method is one chunk when it fits.
2. A class chunk holds its definition, docstring, attributes and method signatures. Method
   bodies are in their own chunks.
3. Code outside functions and classes forms module chunks.
4. The embedding input is a short header with the file path and symbol name, followed by the
   code. Tokens are counted on this complete input with the embedding model's own tokenizer.
5. Code that does not fit is split at statement boundaries, then at lines, and only as a last
   resort inside a line. Each part keeps its symbol and exact source range.
6. The target size is configurable and may be lower than the limit, to leave room for the
   question during reranking. M4 measures suitable values.

### Identity and versions

| Value | Built from | Purpose |
|---|---|---|
| Chunk identity | Repository, file path, chunk kind, qualified symbol name, occurrence number and part number | Follow the same chunk across commits |
| Content hash | SHA-256 of the exact source bytes of the chunk | Detect changed code |
| Embedding input hash | SHA-256 of the complete embedding input | Decide whether to embed again |
| Source version | Commit SHA | Link to the exact source |
| Chunker version | Number increased when chunking rules change | Detect outdated chunks |
| Embedding version | Model name and exact revision | Prevent mixing incompatible vectors |

Line numbers are not part of the identity, hashes or embedding input. Adding a line at the top
of a file moves its functions but does not change them. The occurrence number separates
definitions with the same name in one file.

A new chunker or embedding version requires a full reindex.

## Alternatives

- **Fixed-size text windows:** simple and independent of language, but they cut through functions
  and blur citations. They remain a useful comparison for evaluation.
- **One chunk per file:** exceeds the limit for most files.
- **Content hash as identity:** cannot tell an edited function from a deleted and a new one, and
  identical functions in different files would collide.
- **Line range as identity:** changes after almost every edit.

## Consequences

- Renaming a file or symbol creates a new identity and a new embedding, because the path and name
  are part of the embedding input.
- Adding a definition with a duplicate name can shift occurrence numbers. The hashes still detect
  this, at the cost of some extra embedding.
- Splitting depends on the tokenizer, so changing the embedding model can change chunks.
