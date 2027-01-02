# ADR 0019: Loading the embedding model

- **Status:** Accepted
- **Date:** 2027-01-02

## Context

The project uses Sentence Transformers with `BAAI/bge-small-en-v1.5` ([ADR 0001](0001-core-technology-stack.md)).
Its library needs PyTorch, which brings GPU packages on Linux by default. The weights have 133 MB and come
from another organization. Some formats for weights can run code when they are loaded, and the library
downloads missing files by itself. It also cuts off inputs above 512 tokens without an error, which
would make a citation point to code that the vector does not cover.

[ADR 0015](0015-token-limit-and-splitting.md) requires that the model has the revision of our tokenizer and
gives the same tokens.

## Decision

### Packages

1. `sentence-transformers==6.3.0`, `transformers==5.27.1`, `torch==2.16.0` and `huggingface-hub==2.9.0` are
   pinned exactly. `tokenizers` stays at 0.23.3.
2. PyTorch comes only from its own index of CPU builds, and every other package from PyPI. A test checks
   that the lockfile has no GPU packages.

### Files

3. `BGE_SMALL` lists the ten files that the model needs, with their sizes and SHA-256. Hugging Face
   publishes the SHA-256 of the weights. For the others it publishes only Git blob IDs. Their SHA-256 was
   calculated from files with exactly these IDs.
4. They are stored in `<CODERAG_DATA_DIR>/models/bge-small-en-v1.5/<revision>/`, and never in Git.
5. Before every load, the folder must have exactly these files with these contents. Any other file or
   folder, a symbolic link and a Windows junction are errors, even if the content behind a link is right.
   So the only weights are `model.safetensors`, a format that holds only numbers, and there is no code.
   Remote code is switched off as well.
   The folders above it, `models` and `bge-small-en-v1.5`, and the lock file must not be links either.
   Otherwise the model would be outside the data directory, and a repair would delete the files of someone
   else. The command stops before it creates, locks or deletes anything, and the user has to remove the
   link. The data directory itself may be a link, because the user chose it.

### Download

6. Only `python -m app.embeddings download` downloads the model. Loading uses no network.
7. Files are collected in `<revision>.partial`. After all of them were checked, the folder is renamed in one
   step. So an interrupted download never looks complete.
8. Running the command again keeps files that are right, deletes everything else in the folder and fetches
   what is missing. This also repairs a damaged model. A file that was not finished starts again, because
   `huggingface-hub` 2.9.0 continues a file only within one run. The cleanup reads and deletes one entry at
   a time, so its memory does not depend on the number of files. It never follows links.
9. Everything together may take 900 seconds. The download has a process of its own, which is killed then,
   because a call of the library cannot be interrupted. It also ends if the command itself is killed.
   Without new data, one attempt ends after 10 seconds, the default of the library.
10. The Xet protocol is switched off, because it does not follow this limit. So are telemetry and stored
    accounts. A file lock prevents two downloads at once.

### Use

11. `EmbeddingModel` is the interface. It has `embed_chunk` and `embed_question`, because the model expects
    an instruction before questions, and never before the texts that are searched.
12. It counts the complete input with `EmbeddingTokenizer`, with the instruction and the special tokens.
    Above 512 it is an error, and the model does not see it. A vector must have 384 numbers and the length
    1, with a tolerance of 0.00001 for 32-bit numbers.
13. `SentenceTransformerModel` loads the model for the first text, once for each object. Threads can share
    it and take turns. Importing it does not import PyTorch, so the ingestion stays as fast as before.
14. After loading, its steps must be the Transformer, pooling with the first token (CLS), and normalization,
    with a limit of 512 tokens. Its tokenizer must give the same token IDs as ours for a sample.
15. The number of CPU threads is the default of PyTorch. It is no decision yet. Issue 46 measures batches.

### Tests

16. `FakeEmbeddingModel` makes vectors from a hash of the text and has the same checks. It lives in the tests.
17. Tests with the real model have the marker `real_model` and are skipped without the model. CI does not
    download it, so their local result belongs into the pull request.

## Measurements

On the laptop of ADR 0012 (Ryzen 7 5700U, 8 cores, 16 GB of memory, 4.3 GB of it free), Windows, Python 3.12.

### Size

| | Windows | Linux |
|---|---|---|
| Download of the 25 new packages | 221 MB | 315 MB |
| Their size after unpacking | 841 MB | 1,127 MB |
| PyTorch in it | 132 MB, unpacked 545 MB | 223 MB, unpacked 806 MB |
| The model | 134 MB | 134 MB |

The sizes come from the file lists of the packages. Six small packages with together less than 0.4 MB are
not counted. On Windows, `.venv` grew from 148 to 1,002 MB.

### Start

| Step | Median | Highest |
|---|---|---|
| Importing the libraries | 9.7 s | 9.8 s |
| Importing them for the first time, before Python has cached its compiled files | 18.6 s | one run |
| Checking all files | 0.09 s | 0.11 s |
| Loading the model, including this check | 0.49 s | 0.55 s |

Five runs, each in a new process. The model file was already in the cache of Windows, so the first load after
a restart takes longer. Nearly all the time is the import of the libraries.

### Memory

Highest values of 20 runs, in MiB. "RAM" is the peak working set. "Reserved" is the private memory that Windows
must be able to provide, which is more than what is used.

| After | RAM | Reserved |
|---|---|---|
| The start of the application | 32 | 23 |
| Importing the libraries | 407 | 857 |
| Loading the model | 557 | 1,038 |
| Single texts of up to 512 tokens | **587** | **1,054** |

The number of threads made no relevant difference. Batches will need more, which issue 46 measures. An
ingestion can need about 790 MB without the model ([ADR 0017](0017-parser-memory-limit.md)), so both together
could need about 1.4 GB of RAM. This sum was not measured.

### Threads

Milliseconds for one text, as the median of five runs with 20 repetitions each:

| Threads | 32 tokens | 128 tokens | 384 tokens | 512 tokens |
|---|---|---|---|---|
| 2 | 34 | 76 | 201 | 276 |
| 4 | **25** | 52 | 152 | 208 |
| 8 | 29 | 52 | **123** | 172 |
| Default, which is 8 here | 29 | 51 | 129 | **169** |

- Rows 8 and "default" are the same setting, so their difference shows the noise of the measurement.
- More threads help long texts. Short texts were fastest with 4.
- **These are single texts. They say nothing reliable about batches or the time for a repository.** They do
  show that the 600 seconds for indexing must be examined: 33,750 texts of 128 tokens, one after another,
  would take about 29 minutes.

### Tokens

All 1,715 chunks of Flask (`49943b5a`) and 33,747 chunks of FastAPI (`f36b866a`) gave the same token IDs with both
tokenizers. This includes documents and other languages than Python. Transformers builds its tokenizer from
`vocab.txt` and not from `tokenizer.json`, so equal files alone would not prove this.

### Recovery

The first real download was stopped after 110 seconds by another time limit. The next run took 5 seconds,
because the weights were complete already. In a copy of the model with a changed `config.json` and an added
Python file, the command replaced the first and deleted the second.

### Cleanup

Peak memory of Python for deleting unexpected empty files, half of them in a folder. Reading all names first
needed 509 KiB for 2,000 files and 5,077 KiB for 20,000. Reading them one by one needed 410 KiB for both, in
about the same time.

## Alternatives

- **Only `transformers`, without Sentence Transformers:** saves about 47 MB of downloads, but we would write
  pooling and normalization ourselves. M4 can use the same library for the reranker.
- **ONNX Runtime:** the model is also published in its format. It needs no PyTorch and would start faster,
  but it changes the approved technology. Consider it if the speed in issue 46 is not enough.
- **Downloading when the model is first used:** convenient, but a search or an ingestion would suddenly need a
  network and minutes of time.
- **Using the cache of `huggingface-hub`:** shares files with other programs, which can change them, and uses
  links on some systems.
- **Checking the files only after the download:** saves 0.1 seconds, but does not notice later changes.
- **The real model in CI:** would find problems earlier, but every run would depend on another service.

## Consequences

- The first embedding of a process takes about 10 seconds. A search command will feel slow, while a server
  pays this once.
- CI installs about 1.1 GB more, although it does not use PyTorch for its tests. It is needed for type checks.
- CI cannot notice a problem that only the real model has.
- The checks protect against wrong, damaged and unexpected files. They do not stop a program that runs with
  the rights of the user and changes a file, or adds a link, between a check and the next step.
- Callers of `EmbeddingModel` need to handle only `EmbeddingError` for a missing or damaged model, because
  `ModelFilesError` is one.
- A program that has loaded the model keeps using it while the command repairs the files. This worked on
  Windows with a damaged settings file.
- New versions of these packages can change vectors without a new revision of the model. Issue 48 must decide
  what belongs to the version of the embedding configuration.
