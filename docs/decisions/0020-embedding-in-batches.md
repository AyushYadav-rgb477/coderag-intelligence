# ADR 0020: Embedding in batches

- **Status:** Accepted
- **Date:** 2027-01-02

## Context

[ADR 0019](0019-loading-the-embedding-model.md) embeds one text at a time. An ingestion has thousands of chunks,
which should not all be in memory. The texts of a batch are filled up to the longest one, so mixed lengths
waste time. A running batch cannot be interrupted, so a large one makes a time limit less exact.

## Decision

1. `EmbeddingModel.embed_chunks` takes any iterable of texts and a `Deadline`, and yields one vector for each
   text, in the same order. Duplicates are embedded like all others.
2. It reads **64 texts** at a time, sorts them by their number of tokens, and gives the model **8 of them** at
   once. Texts of equal length keep their order, so the same texts always get the same batches.
3. The next 64 texts are read only after all vectors of the last ones were taken. The texts are released
   before. Nothing else is read ahead.
4. Each text gets the checks of ADR 0019 while it is collected. An empty text or one above 512 tokens is an
   error, and nothing of its window is embedded. Nothing is skipped or cut off. Vectors of earlier windows
   were given to the caller already, so a caller must not publish anything before the end.
5. Each vector gets the checks of ADR 0019. A wrong number of vectors is an error too.
6. The deadline is checked before and after each text is read, after its tokens are counted, after loading the
   model, before and after each batch, before each vector is returned, and after the last text. So a complete
   result means that there was still time. If no time is left, finished vectors are not returned.
7. The number of CPU threads stays the default of PyTorch, one for each core.
8. A vector from a batch may differ from the one of the single text by **0.000001** in each number. Only tests
   use this value. The tolerance for the length of a vector stays at 0.00001.

The ingestion does not call this yet, and `CODERAG_INDEX_TIMEOUT_SECONDS` stays at 600. ADR 0021 proposes how
issue 48 can use it.

## Measurements

On the laptop of ADR 0012 (Ryzen 7 5700U, 8 cores, 16 GB of memory), Windows, Python 3.12, connected to power.
"RAM" is the peak working set of the application, in MiB.

### Batch size

256 random chunks of FastAPI with 302 tokens on average, sorted by length, 8 threads. Each run in a new
process. Median of 3 to 5 runs. Sizes 32 and 64 ran once.

| Texts in a batch | Tokens per second | RAM | Longest batch |
|---|---|---|---|
| 1 | 3,325 | 571 | 0.8 s |
| 4 | 3,609 | 606 | 0.6 s |
| **8** | **3,515** | **646** | **1.0 s** |
| 16 | 3,475 | 746 | 2.1 s |
| 32 | 3,522 | 874 | 3.3 s |
| 64 | 2,908 | 1,046 | 7.7 s |

Equal runs differ by about 10%, so 4 to 32 are equally fast. One text already keeps all cores busy. 8 needs less
memory than larger sizes and exceeds a deadline by less.

### Threads

| Threads | Texts in a batch | Tokens per second |
|---|---|---|
| 2 | 16 | 2,051 |
| 4 | 16 | 2,622 |
| 6 | 16 | 3,387 |
| **8, the default here** | 16 | 3,475 |
| 16 | 8 | 3,044 and 3,199 |

### Window

How many more tokens are calculated because of padding, with 8 texts in a batch. Calculated from the lengths:

| Texts in a window | Flask | FastAPI |
|---|---|---|
| 8 | 48% | 19% |
| 32 | 16% | 8% |
| **64** | **8%** | **5%** |
| 128 | 4% | 3% |

### Differences between batches and single texts

For 128 chunks each of Flask and FastAPI, no number differed by more than 0.00000021, with 8, 16 and 32 texts in a
batch.

### Longest batches

40 batches of 8 texts with 512 tokens each: 1.16 s in the middle and **1.34 s at most**. The longest batch of the
FastAPI run below took **2.62 s**, although its texts have at most 384 tokens. The reason was not examined.
Other programs ran too, so this can happen with any batch.

### Start

Three runs, each in a new process. Windows had the files in its cache already, so the first start after a
restart of the computer takes longer.

| Step | Time |
|---|---|
| Importing the libraries | 9.5 to 9.7 s |
| Checking and loading the model | 0.5 s |
| First batch of 8 texts | 0.8 to 1.0 s |
| The same batch again | 0.8 to 0.9 s |

So nearly all of the cold start is the import. The first batch is not clearly slower than later ones.

### Texts with very long words

A word above 100 characters is one unknown token, so 512 tokens do not limit the size of a text. Only the limit
for files does, 1 MB by default. RAM was 550 before these runs:

| Texts | Tokens of each | RAM |
|---|---|---|
| 64 with one word of 10,000 characters | 3 | 568 |
| 64 with one word of 100,000 characters | 3 | 613 |
| 64 with 510 words of 101 characters | 512 | 692 |
| 16 with one word of 1,048,000 characters | 3 | 1,026 |
| 50 with one word of 1,048,000 characters, all that `CODERAG_MAX_SOURCE_MB` allows | 3 | **1,097** |

Most of the last two comes from the tokenizer, which processes 8 such texts at once. The memory is
bounded, but by the limits for files and not by the number of tokens. Characters outside of ASCII were not
measured here and can need more.

### A complete repository

Commit `f36b866a78e6593d2d29ea61cf679a543ea81cb7` of FastAPI, with the default settings. One process read,
parsed and chunked the files and embedded every chunk with `embed_chunks`. The vectors were counted and dropped.
Nothing was stored. The measurement had a deadline of its own, and no setting was changed. The code was commit
`e6b3807`, which has the same batches as the final one. The final one only checks the deadline more often.

| | Value |
|---|---|
| Chunks | 33,747, in 4,219 batches |
| Tokens | 10,019,064, which is 297 for each chunk |
| **Time for everything** | **3,313 s (55 minutes)** |
| Cold start in it: importing and loading | 10 s |
| The rest, without the cold start | 3,303 s |
| Calculating vectors in it | 3,196 s |
| Reading, parsing and chunking in it | 79 s |
| Speed of the calculation | 3,135 tokens per second |
| Speed without the cold start | 3,033 tokens and 10.2 chunks per second |
| Batch in the middle, longest batch | 0.87 s, 2.62 s |
| RAM after loading, peak | 559 MiB, **741 MiB** |
| Reserved memory after loading, peak | 1,041 MiB, **1,290 MiB** |

- **Memory does not grow in proportion to the repository.** After one minute the peak of RAM was 691 MiB, after nine
  minutes 735 MiB, and at the end 741 MiB. Windows moved a part of it out of RAM after about 25 minutes, so the
  reserved memory says more about the rest: it was 1,180 MiB on average in the first ten minutes and
  1,232 MiB in the last ten. It went up and down between 1,123 and 1,257 MiB. This slow increase of about
  50 MiB was not explained. A much larger repository could show whether it continues.
- The speed was between 157,000 and 213,000 tokens in each minute, without a lasting decrease.
- It was about 10% slower than the short runs above. Those had predicted 48 minutes.
- The battery went from 85 to 77% although the power supply was connected, so the laptop may have had less
  power than it could use.
- The parser process is not included in the memory. ADR 0018 measured 37 MiB for it.
- ADR 0018 counted 33,750 chunks in another commit of FastAPI.

Flask (`49943b5a94413a530761350f04e896f76e8d620e`) had 1,715 chunks with 383,314 tokens. It took 137 s, including
10 s for the cold start, with a peak of 688 MiB.

**Estimate for a complete ingestion, not measured:** storing the rows adds little, because the whole ingestion
without vectors took 72 s in ADR 0018. So FastAPI would need about 55 minutes, more than five times the 600
seconds. Writing vectors to Qdrant is not included. In 600 seconds, about 1.6 million tokens are possible.

## Alternatives

- **Larger batches:** need more memory and are not faster here. A GPU would change this.
- **Sorting all texts:** avoids nearly all padding, but needs all of them in memory.
- **A maximum number of tokens or characters for a batch:** would limit the memory for very long words, but is
  another limit. It was not needed for real repositories.
- **Embedding duplicate texts once:** FastAPI has 7% fewer different inputs, with 9% fewer tokens. It needs
  memory for all hashes, or the reuse of vectors that is planned for M8.
- **A list as the result:** simpler, but holds all vectors in memory.

## Consequences

- Embedding a repository like FastAPI does not fit into the 600 seconds, with any batch size or number of
  threads. A repository like Flask does.
- A deadline can be exceeded by one batch, by loading the model, or by the time for reading one text. Reading
  includes parsing and chunking a file, if the caller does this while the texts are read.
- Threads that share a model take turns for each batch.
