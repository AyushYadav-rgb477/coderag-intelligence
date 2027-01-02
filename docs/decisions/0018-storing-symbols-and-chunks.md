# ADR 0018: Storing symbols and chunks

- **Status:** Accepted
- **Date:** 2027-01-01

## Context

The parser and the chunker existed, but the ingestion stored only the metadata of files. Connecting
them must keep the guarantees of [ADR 0010](0010-atomic-ingestion-and-recovery.md): one ingestion is
stored completely or not at all. It must also answer which commit is indexed, how long an ingestion
may take, how much memory it needs, and what happens to the chunks of older commits.

## Decision

### Source bytes

`read_files` gives each included file its original bytes from Git. The same bytes are hashed, parsed
and chunked. Files are processed one at a time, and nothing is written to the disk. The database does
not store the source. Spans lead back to the bytes in the repository that the ingestion keeps.

### The indexed commit

One row in `repository_indexes` names the indexed commit of a repository, with the chunker version and
the target number of tokens. It is the only source for this answer. Never conclude it from a date, the
highest ID or the chunks that exist. The row also exists for a commit without included files, so an
empty index is different from no index.

Only this commit has symbols and chunks. Everything about them belongs to the row and is deleted with
it. Older commits keep their file metadata.

A new ingestion deletes the old index and writes the new one in the transaction of ADR 0010. Until the
commit, others see the old index. After any failure it is still there. Indexing the same commit again
does the same, so changed settings leave nothing outdated. The rows of files keep their IDs
([ADR 0011](0011-stable-file-ids.md)).

### Tables

- `indexed_files` has the outcome of parsing. It is empty if no parser supports the language.
  `has_statement_starts` tells whether the parser gave the places where statements start. If not, large
  code was split at lines ([ADR 0015](0015-token-limit-and-splitting.md)). The chunks alone do not show
  this, because a statement can also be larger than a chunk. The places themselves are not stored.
- `diagnostics`, `definitions`, `imports`, `module_names` and `chunks` have the file and a position in
  source order as their key. `definition_decorators`, `chunk_spans` and `chunk_definitions` belong to
  one definition or chunk.
- A chunk has its identity, both hashes, the number of tokens, and the header that was really used.
  With the spans and the source this gives exactly the text for the embedding model.
- Foreign keys, unique constraints and checks reject rows that contradict each other. The index can
  only name a commit of its own repository, and only files of that commit.

Later milestones refer to a chunk by its identity, not by its key. The file ID in the key is another
one in every commit.

In `chunks` and `definitions`, only the primary key starts with `file_id`. With another such index,
PostgreSQL chose the wrong one to check foreign keys while it had no statistics. For five files with
10,000 functions each, all statements then took 84 seconds instead of 15.

### Time

`CODERAG_INDEX_TIMEOUT_SECONDS`, 600 by default, covers everything after the fetch: reading, parsing,
chunking, storing and deleting old rows. It is checked before parsing and before chunking each file,
before each batch, before rows are deleted, and before the folders change and before the commit. The
limit for fetching stays at 120 seconds. Every step asks for the time that is left when it starts, so Git
never gets time that another step has used.

A check cannot interrupt a step that is running. These can exceed the limit:

| Step | Longest time |
|---|---|
| Chunking one file | About 35 seconds were measured for a hostile file of 1 MB |
| Parsing one file | `CODERAG_PARSE_TIMEOUT_SECONDS`, and the limits for starting and stopping the process |
| One database statement | `CODERAG_FETCH_TIMEOUT_SECONDS`. A batch has at most 12 statements |
| Moving the folders | Not limited, normally far below a second |
| The commit itself | Not limited by the application |

### Failures

| Failure | Result |
|---|---|
| A file fails: time, crash, memory, wrong answer, or a limit for symbols | Its reason is stored, and it gets text chunks. The ingestion continues |
| A file has syntax errors | Its usable symbols are stored with the diagnostics |
| The places of statements are missing, because a file has too many statements or symbols | Its symbols are stored, its large code is split at lines, and the file is marked |
| The parser process cannot start or stop, or its memory limit cannot be set | Nothing is stored |
| The chunker or the database fails, or time runs out | Nothing is stored |

The command prints how many files are affected and why. There is no limit for the number of failed
files. If every file took the full time, the time limit would end the ingestion.

### Batches

Rows of all tables are collected and written together. A batch has at most 1,000 rows in total, and at
most `CODERAG_MAX_FILE_MB` of text from the repository, such as paths and names. Both limits existed
before. The second one is needed: a name can have 1,000 characters, so 1,000 rows could hold several
megabytes. A single row above it gets its own batch. One file can be spread over several batches,
because all of them are in one transaction.

## Measurements

On the owner's machine (Windows, CPU only), with a local test database. Fetching is not included,
except for Flask, which was fetched from GitHub. Django and CPython need higher limits than the default
ones and were measured only to see larger sizes.

| Repository | Files | Source | Definitions | Chunks | Time | Application | Parser |
|---|---|---|---|---|---|---|---|
| Flask | 229 | 1.2 MB | 1,622 | 1,715 | 6 s | 98 MiB | 32 MiB |
| FastAPI | 3,126 | 23.4 MB | 7,670 | 33,750 | 72 s | 152 MiB | 37 MiB |

Four ingestions of different repositories at the same time:

| Repository | Files | Source | Definitions | Chunks | Time | Application | Parser |
|---|---|---|---|---|---|---|---|
| FastAPI | 3,126 | 23.4 MB | 7,670 | 33,750 | 131 s | 151 MiB | 37 MiB |
| Django | 5,666 | 37.0 MB | 44,302 | 65,733 | 165 s | 137 MiB | 43 MiB |
| CPython | 5,546 | 107.3 MB | 96,978 | 161,272 | 305 s | 133 MiB | 51 MiB |
| Five files with 9,990 methods and very long names | 5 | 1.0 MB | 49,955 | 51,107 | 103 s | 207 MiB | 57 MiB |

- Memory is the highest working set of each process. The two values need not occur together, so their
  sum is an upper estimate: 264 MiB in the worst case here. The application did not need more with a
  larger repository.
- The applications and parsers of all four together needed at most 816 MiB, as the sum of these values.
  The test database keeps its data in memory and used up to 1.1 GiB, so that says nothing about a normal
  database.
- Chunking takes most of the time, and large documents more than code.
- These repositories do not reach the limits. ADR 0017 explains the worst case: 512 MB for the
  parser, and in total about 790 MB for one ingestion. This change does not raise it.

600 seconds leave a margin. At the speed of FastAPI, the default limit of 50 MB takes about 160 seconds
alone. A slower computer, several ingestions at once or a hostile repository can still reach it.

## Alternatives

- **Keep the chunks of every commit:** grows with each commit, and nothing reads them before M8. File
  metadata is small and stays.
- **A column that marks the indexed commit:** cannot hold the settings of the index without repeating
  them, and deleting the index would need a statement for each table.
- **Skip a commit that is already indexed:** faster, but changed settings would have no effect.
- **Stop after a number of failed files:** needs another limit without a measured reason.
- **Keep the limit of 120 seconds:** FastAPI alone is near it, and two ingestions at once exceed it.
- **Store the source of each chunk:** repeats the content of Git, which the hashes already check.

## Consequences

- Before an API can start ingestions, decide how many may run at once and what happens to further
  requests. Nothing limits this now. Different repositories can be indexed at the same time, and in the
  worst case each one needs about 790 MB. The same repository is protected by its locks.
- After the migration, no repository has an index until it is ingested again. Undoing the migration
  deletes all indexes and keeps the files.
- Indexing holds one transaction open for minutes. PostgreSQL cannot clean up old rows during it.
- An old index is deleted in one statement, which must finish within the statement limit.
- Work on chunks in later milestones must use the indexed commit from `repository_indexes`.
