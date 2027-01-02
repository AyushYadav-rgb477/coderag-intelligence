# Architecture

The planned design of CodeRAG Intelligence. Only `ingestion`, `parsers`, `chunking`,
`embeddings` and parts of `database` and `indexing` exist so far, so most of this document describes what will be built. Update it in the same pull request as any change to the design.

- Reasons and alternatives for each major decision are in [decisions/](decisions/README.md).
- Requirement IDs refer to [REQUIREMENTS.md](REQUIREMENTS.md).

## Overview

```mermaid
flowchart LR
    user[Developer] --> ui[React frontend]
    ui --> api[FastAPI backend]
    api --> query[Query engine]
    api --> pg[(PostgreSQL)]
    worker[Indexing worker] --> pg
    worker --> qdrant[(Qdrant)]
    worker --> files[(Filesystem)]
    worker --> github[GitHub]
    query --> pg
    query --> qdrant
    query --> files
    query --> llm[LLM provider]
```

| Process | Responsibility |
|---|---|
| Frontend | Displays repositories, answers, source code and graphs. It holds no business logic. |
| API | Validates requests, creates indexing jobs and answers questions. |
| Indexing worker | Clones, parses, embeds and indexes. It runs separately, because this work is slow and CPU-heavy. |

The API and worker are one Python codebase with two entry points.

## Backend modules

| Module | Responsibility | Milestone |
|---|---|---|
| `ingestion` | URL validation, cloning, filtering and language detection | M1 |
| `database` | PostgreSQL models, queries and migrations | M1 |
| `parsers` | Tree-sitter parsing and symbol extraction for each language | M2, M9 |
| `chunking` | Chunk creation, token limits and chunk identity | M2 |
| `embeddings` | Embedding model interface | M3 |
| `indexing` | Building, updating and publishing index versions | M3, M8 |
| `retrieval` | Dense, sparse, fusion, reranking and graph expansion | M3 to M5 |
| `graph` | Dependency graph construction and traversal | M5 |
| `providers` | LLM provider interface and implementations | M6 |
| `generation` | Prompts, context assembly, answers and citations | M6 |
| `verification` | Citation and faithfulness checks | M7 |
| `workflows` | Adaptive workflow in LangGraph | M7 |
| `api` | HTTP routes and schemas | M6.5, M11 |

Rules between modules:

- `api` and `workflows` may use the other modules. The other modules never import them.
- Only `database` talks to PostgreSQL, only the vector store code in `indexing` and
  `retrieval` talks to Qdrant, and only `providers` talks to an LLM.
- Interfaces exist where more than one implementation is planned: parsers, embedding models,
  retrievers and LLM providers. Other code stays direct.

## Storage

Each kind of data has one owner. See [ADR 0002](decisions/0002-storage-responsibilities.md).

| Storage | Holds | If it is lost |
|---|---|---|
| PostgreSQL | Repositories, commits, files, chunks, index versions, jobs and cached responses | Restore a backup or index again |
| Qdrant | Vectors and the fields needed to filter them | Rebuild from PostgreSQL |
| Filesystem | Bare Git clones, BM25 index files, graph snapshots and downloaded models | Clone or rebuild |
| BM25 | In-memory keyword index, loaded from a file | Rebuild from chunks |
| NetworkX | In-memory graph, loaded from a snapshot | Rebuild from source |

PostgreSQL decides which index version is active. The other stores never decide this.

### Ingestion tables

```mermaid
erDiagram
    repositories ||--o{ commits : has
    commits ||--o{ files : contains
    repositories {
        bigint id PK
        text url UK "normalized"
    }
    commits {
        bigint id PK
        bigint repository_id FK
        text commit_sha "unique in the repository"
    }
    files {
        bigint id PK
        bigint commit_id FK
        text path "display only"
        bytea path_hash "unique in the commit"
        text skip_reason "skipped files only"
        text language "included files only"
        bigint size_bytes "included files only"
        bytea content_hash "included files only"
        bigint line_count "included files only"
    }
```

Both hashes are SHA-256 digests, of the path's and the file's original bytes in Git. Database
constraints reject duplicates, invalid values and rows that mix included and skipped files.
Deleting a repository deletes its commits, files and index. Migrations create the tables. See
[ADR 0009](decisions/0009-database-access-and-migrations.md).

### Index tables

```mermaid
erDiagram
    repositories ||--o| repository_indexes : "has at most one"
    commits ||--o| repository_indexes : "is named by"
    repository_indexes ||--o{ indexed_files : contains
    files ||--o| indexed_files : "is indexed as"
    indexed_files ||--o{ diagnostics : has
    indexed_files ||--o{ definitions : has
    indexed_files ||--o{ imports : has
    indexed_files ||--o{ module_names : has
    indexed_files ||--o{ chunks : has
    definitions ||--o{ definition_decorators : has
    chunks ||--|{ chunk_spans : "has in order"
    chunks ||--o{ chunk_definitions : has
    definitions ||--o{ chunk_definitions : "is in"
    repository_indexes {
        bigint repository_id PK
        bigint commit_id FK "the indexed commit"
        int chunker_version
        int target_tokens
    }
    indexed_files {
        bigint file_id PK
        bigint commit_id FK
        text parse_outcome "empty without a parser"
        bigint diagnostic_count
        boolean has_statement_starts "false if split at lines"
    }
    chunks {
        bigint file_id PK
        int position PK
        bytea identity "unique in the file"
        bytea content_hash
        bytea embedding_input_hash
        int token_count
    }
```

The row in `repository_indexes` is the only answer to the question which commit is indexed. It also
exists for a commit without files. Everything below it is deleted with it. All other rows have the key
of their file and a position in source order. The source text itself stays in Git. See
[ADR 0018](decisions/0018-storing-symbols-and-chunks.md).

## Pipeline A: ingestion and indexing

```mermaid
flowchart TD
    url[Repository URL] --> validate[Validate and normalize URL]
    validate --> clone[Fetch into a bare repository]
    clone --> resolve[Resolve and record commit SHA]
    resolve --> filter[Filter files and detect language]
    filter --> parse[Parse into syntax trees]
    parse --> chunk[Create chunks]
    parse --> deps[Build dependency graph]
    chunk --> embed[Generate embeddings]
    embed --> vectors[Write vectors]
    chunk --> sparse[Build BM25 index]
    vectors --> check[Check consistency]
    sparse --> check
    deps --> check
    check --> publish[Publish index version]
```

- **Fetch:** files are read from Git objects and are never checked out. This keeps content
  identical on every platform and avoids hooks, filters and symbolic links. See
  [ADR 0008](decisions/0008-deterministic-source-extraction.md).
- **Parse:** a separate process parses one file at a time and is replaced if it crashes or takes too
  long. Syntax trees never leave it. See [ADR 0012](decisions/0012-isolated-source-parser.md).
  It returns the positions of definitions, imports and module-level names. The application checks
  them and reads the names from the original source. See
  [ADR 0013](decisions/0013-symbols-and-imports.md).
- **Chunk:** chunks follow code structure and stay within the embedding model's token limit. See
  [ADR 0007](decisions/0007-chunking-and-identity.md). A chunk can have several source spans. They
  are defined in [ADR 0014](decisions/0014-chunk-spans-and-hashes.md), together with all hashes.
  Larger code is split as in [ADR 0015](decisions/0015-token-limit-and-splitting.md).
- **Embed:** the model runs on the CPU, from files that a separate command downloaded and that are checked
  before loading. It is loaded for the first text and never uses the network. Chunks are embedded in small
  batches, and only 64 texts are in memory at once. The ingestion does not call it yet. See
  [ADR 0019](decisions/0019-loading-the-embedding-model.md) and
  [ADR 0020](decisions/0020-embedding-in-batches.md).
- **Write vectors:** all repositories share one Qdrant collection. Every request names the repository and the build,
  and every build has its own point IDs, so it cannot change another one. Each request has a time limit and is
  sent once. The ingestion does not call this yet. See [ADR 0022](decisions/0022-vector-collection.md).
- **Publish:** a version becomes searchable only after every index passes its checks.

If any step fails, the job records the error and the new version is not published.

The steps up to parsing and chunking exist and run from the command line. They work as one unit:

```mermaid
flowchart TD
    lock[Lock the folders, then the database] --> recover[Settle an interrupted ingestion]
    recover --> fetch[Fetch into a temporary folder]
    fetch --> store[Read, parse, chunk and store each file in one open transaction]
    store --> move[Move the new folder into place, keep the old one]
    move --> commit{Commit}
    commit -->|Stored| clean[Delete the old folder]
    commit -->|Rolled back| undo[Bring the old folder back]
    commit -->|Not known| keep[Keep both folders for recovery]
```

See [ADR 0010](decisions/0010-atomic-ingestion-and-recovery.md). Fetching and indexing each have their
own time limit. If the one for indexing passes before the commit, the old index stays.

## Pipeline B: query processing

```mermaid
flowchart TD
    question[Question] --> classify[Classify question]
    classify --> retrieve[Dense and BM25 retrieval]
    classify -->|Relationship question| expand[Graph retrieval]
    retrieve --> fuse[Reciprocal Rank Fusion]
    expand --> fuse
    fuse --> rerank[Cross-encoder reranking]
    rerank --> grade{Enough evidence?}
    grade -->|No, retries left| rewrite[Rewrite query]
    rewrite --> retrieve
    grade -->|No, limit reached| abstain[Abstain]
    grade -->|Yes| assemble[Assemble context]
    assemble --> generate[Generate answer]
    generate --> verify{Citations and claims valid?}
    verify -->|Yes| answer[Answer with citations]
    verify -->|No| abstain
```

M6 delivers the straight path without classification, grading and retries. M7 adds the rest.

- Each stage can be turned off by configuration, so that experiments E1 to E6 in
  [EVALUATION.md](EVALUATION.md) use the same code.
- One question allows at most two retrieval retries by default, plus a limit on the total
  number of LLM calls.
- The model cites short labels for the supplied chunks. The application turns those labels into
  file paths, lines and links from stored data, so the model never writes a location itself.
- Every question uses the index version that was active when it started.

## Pipeline C: incremental indexing

```mermaid
flowchart TD
    update[New commit] --> diff[Compare both commit trees]
    diff --> added[Added files]
    diff --> modified[Modified files]
    diff --> deleted[Deleted files]
    added --> rechunk[Parse and chunk]
    modified --> rechunk
    rechunk --> compare[Compare identities and hashes]
    compare --> write[Embed and add changed chunks]
    deleted --> retire[Retire old chunks]
    compare --> retire
    write --> refresh[Refresh BM25 index and graph]
    retire --> refresh
    refresh --> check[Check consistency]
    check --> publish[Publish new version]
```

Index versions of one repository and branch are numbered in order. A chunk records the version
that added it and the version that retired it. Version 5, for example, contains every chunk
added in version 5 or earlier and not retired by then.

- Unchanged vectors are not touched, and only changed chunks are embedded again.
- Questions keep using the old version until the new one is published.
- After a failure, the unpublished additions and retirements are undone.
- BM25 depends on statistics for the whole repository. Changed chunks are tokenized again, and
  the statistics are then recalculated.
- A changed file can affect relationships in other files, so links into it are resolved again.

M8 confirms the details against a full reindex, which must give the same result.

## Trust boundaries

```mermaid
flowchart LR
    subgraph untrusted[Untrusted]
        input[User input]
        repo[Repository content]
        output[LLM output]
    end
    subgraph trusted[Application]
        checks[Validation, limits and isolation]
        core[Core logic]
    end
    input --> checks
    repo --> checks
    output --> checks
    checks --> core
```

| Threat | Control | Requirements |
|---|---|---|
| A URL reaches an internal host or local path | Accept only `https://github.com/owner/repository`, rebuild the URL from its parts and do not follow redirects | SEC-02 |
| Git runs repository code | Bare repository, no checkout, no submodules, isolated Git configuration and only the HTTPS protocol | SEC-03 |
| Paths or symbolic links escape the storage folder | Never write repository files by name, and skip symbolic links | SEC-04 |
| Very large or slow repositories | Limits on size, file count and time, with cleanup | SEC-05 |
| Hostile source code breaks a parser | File size, time and memory limits, with parsing in its own process. It is not a security sandbox | SEC-05 |
| Data leaks between repositories | Every search requires a repository scope, checked again when results are loaded. Searches for vectors also require the build | SEC-06 |
| Another program or a website uses the vector store | Connections only from this computer, a required API key, and no CORS. The key is never sent to a proxy or another host | SEC-01, SEC-06 |
| Instructions hidden in code | Code is marked as data, the LLM has no tools, and the application validates its output | SEC-07 |
| Harmful content in answers or code | The frontend escapes code and does not render raw HTML | SEC-07 |
| A changed model file, or code inside a model | A fixed list of files with their SHA-256, only `safetensors` weights, no links in the model's folder or above it, and no code from the model's repository | FR-IDX-01 |
| Slow or failing providers | Timeouts and bounded retries | SEC-08 |
| Secrets in logs or commits | Environment variables, redaction and ignored `.env` files | SEC-01 |

Prompt injection cannot be prevented completely. The controls limit the damage: a successful
injection can produce a wrong answer, but it cannot run code, read another repository or create
a citation to source that was not retrieved.

Questions and retrieved code are sent to the configured LLM provider. With Groq they leave the
machine. With Ollama they stay on it.

## Failure behavior

| Failure | Behavior |
|---|---|
| Database connection breaks during the commit | PostgreSQL is asked for the result on a new connection. If that fails too, both folders are kept and the next ingestion settles them |
| Clone, parse or embedding job fails | The job shows the error, and any earlier index version stays available |
| One file cannot be parsed | It is chunked as plain text, and the reason is stored and reported |
| The parser process cannot start, or its memory limit cannot be set | The ingestion fails, and the index from before stays |
| Indexing takes longer than its time limit | The ingestion fails, and the index from before stays |
| The parser crashes or takes too long | The file is reported as failed, and the next file gets a new parser process |
| A file has too many symbols, too long names or a too large result | The whole file is reported as failed. Its symbols are never cut off silently |
| The embedding model is missing or damaged | It is not loaded. The error names the command that downloads or repairs it |
| The Qdrant collection has other settings | It is not used, changed or deleted. The error names the difference |
| Qdrant is unavailable | Questions fail with a clear error and do not silently use BM25 only |
| LLM provider is unavailable or rate limited | A clear error is returned. Another provider is not used automatically |
| Evidence is weak | The system abstains and shows what it found |

## Open questions

These facts are not verified yet. Do not treat them as settled.

| Question | Settled in |
|---|---|
| How embedding fits into an ingestion, and its time limit. ADR 0020 has the measurements and ADR 0021 a proposal | Issue 48 |
| BM25 library. `rank-bm25` had its last release in 2022, and `bm25s` is actively released | M4 |
| How often the reranker cuts off chunks, and whether it helps with code | M4 |
| Groq account limits and the exact model | M6 |
| How many ingestions may run at once, and what happens to further requests. ADR 0018 has the measurements | Before M6.5 or any other API can start an ingestion |
| Speed and quality of small Ollama models on the owner's CPU | M6 |
| Whether free cloud hosting can run the whole application | M13 |
