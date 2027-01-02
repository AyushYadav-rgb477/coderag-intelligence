# Development Handoff

Context for the next assistant or account. Read [AGENTS.md](../AGENTS.md) first.
Replace outdated content here instead of appending a history.

## Current project state

- **Milestone:** M3, embeddings and vector indexing (third issue)
- **Issue:** [Issue 47, the Qdrant collection](https://github.com/AyushYadav-rgb477/coderag-intelligence/issues/47)
- **Branch:** `feat/qdrant-collection`
- **Base commit on `main`:** `de475abc6fba8b47c27a94c53afcf740c92bc317`
- **Latest commit and working tree:** run `git log -1` and `git status`
- **Application code:** backend settings (`backend/app/config.py`), repository URL validation, the
  complete ingestion with its command line (`backend/app/ingestion/`), database tables and
  migrations (`backend/app/database/`), the isolated Python parser with symbol extraction
  (`backend/app/parsers/`), chunking (`backend/app/chunking/`), the embedding model
  (`backend/app/embeddings/`) and the vector store (`backend/app/indexing/`), which nothing uses yet, and a frontend starting page
  (`frontend/src/App.tsx`)

## Completed work

- M0, M1 and M2 are complete, and their milestones are closed. See [PROGRESS.md](PROGRESS.md).
- Created the M3 issues. The approved order is 45, 46, 47, 48, 49. Issues 35 and 38 are separate.
- Issues 45 and 46, loading the embedding model and embedding in batches, are merged.
- Added the Qdrant servers, the collection and `BuildVectors`, with measurements, for issue 47.

## Modified files

`backend/app/indexing/` is new. In `backend/tests/`, `fake_qdrant.py`, `test_qdrant_connection.py`,
`test_collection_activation.py`, `test_vector_collection.py` and `test_build_vectors.py` are new, and `conftest.py` and `test_config.py` changed.
`compose.yaml`, the CI workflow, `.env.example`, `config.py`, the dependencies, ADR 0022 and the documents that
refer to it.

## Implementation decisions

- Read and write vectors only through `BuildVectors`, which adds the repository and the build to every request.
  Call `prepare_collection` first. Both need a client from `connect`, and every other use of the client belongs
  inside `qdrant_errors`. See [ADR 0022](decisions/0022-vector-collection.md).
- Never use `upload_points` or `upload_collection` of the Qdrant client. They repeat requests.
- `CODERAG_QDRANT_TIMEOUT_SECONDS` limits one whole request, or all of `prepare_collection` together. No failed
  request is repeated. After a timeout, a change may have been made.
- A new collection gives the error 500 until Qdrant activates it. Only `prepare_collection` waits for this, so call
  it before anything else uses the collection.
- Never delete or change an incompatible collection automatically. Increase `SCHEMA_VERSION` with every change of
  the payload, the point IDs or the indexes.
- Put nothing except IDs and hashes into the payload.
- Never put text from the Qdrant server into an error or a log, because it can contain the API key.
- Everything except vectors must work without `CODERAG_QDRANT_API_KEY`, also `docker compose up`.
- Upgrade the Qdrant server and client together, and check `TimedTransport` with new versions of HTTPX and HTTPCore.
- Use the embedding model only through `EmbeddingModel` in `embeddings/model.py`. Embed chunks with
  `embed_chunk` and questions with `embed_question`, because only questions get an instruction. Both
  reject an input above 512 tokens. Sentence Transformers would cut it off without an error.
- Embed many chunks with `embed_chunks`. It yields vectors while it reads, so publish nothing before it has
  ended without an error. Implementations provide `_encode` for a batch, and the interface does all checks.
  Do not change the batch size of 8 or the window of 64 without new measurements. See
  [ADR 0020](decisions/0020-embedding-in-batches.md).
- Create one `SentenceTransformerModel` and share it. It loads the model for the first text. See
  [ADR 0019](decisions/0019-loading-the-embedding-model.md).
- Import `torch`, `transformers` and `sentence_transformers` only inside functions of
  `sentence_transformer.py`. A test checks that the ingestion does not load them.
- Only `python -m app.embeddings download` may download model files. A new revision needs new entries in
  `BGE_SMALL` and the steps in `chunking/bge_tokenizer/README.md`.
- Call `reject_links` before creating, locking, reading or deleting anything below `models`. A linked
  folder above the model once let a repair delete files outside the data directory.
- Tests use `FakeEmbeddingModel`. Tests marked `real_model` are skipped without the model, also in CI.
  Run them locally and report the result after every change to the model, its packages or the tokenizer.
- PyTorch comes from its index for CPU builds. Never add GPU packages to the lockfile.
- Chunks are created by `Chunker.chunk_file`, in the application and without a syntax tree. Load the
  tokenizer once and use one `Chunker` for many files. Increase
  `CHUNKER_VERSION` with every change that gives other chunks, hashes or embedding texts. See
  [ADR 0014](decisions/0014-chunk-spans-and-hashes.md).
- The chunks of a file also depend on `CODERAG_CHUNK_TARGET_TOKENS`. The index stores this
  value with the chunker version. 384 is experimental, and M4 evaluates it with the tokenizer of the reranker. See
  [ADR 0015](decisions/0015-token-limit-and-splitting.md).
- `ParseReport.statement_starts` is `None` if the places are not known. The file is then split at
  lines, and `indexed_files.has_statement_starts` is false. An empty tuple means that there are none.
- Never use `Chunk.header` as the path or name. It can be shorter than both.
- Do not upgrade `tokenizers` to 1.0 before `transformers` allows it.
- Functions and classes inside a function have no chunk. `Chunk.definitions` maps them to the chunk
  of the outermost function. `chunk_definitions` stores this mapping.
- Take the text of a citation from the bytes of the spans. Line numbers are only for navigation.
- Get the text of a chunk only with `embedding_text`, one chunk at a time. Work for each chunk must
  not include the path, because both can be very large.
- Parse only through `ParserProcess`, as a context manager. Never import `syntax_tree.py` in the
  application, because a crash in the native code would end it. Only tests do that. See
  [ADR 0012](decisions/0012-isolated-source-parser.md).
- Every parser process has the limit `CODERAG_PARSER_MEMORY_MB`, and gets no source before the system
  confirms it. Pass the setting to `ParserProcess`. A file at the limit fails with `parser_crashed`,
  because this cannot be told from another crash. See [ADR 0017](decisions/0017-parser-memory-limit.md).
- Anything that needs the syntax tree happens in the parser process, called from `answer` in
  `worker.py`. It sends a `WorkerReport` with positions only. `read_report` in `report_reader.py`
  checks it against the source and creates the `ParseReport` that callers see. To add a field, change
  all three. See [ADR 0013](decisions/0013-symbols-and-imports.md).
- Every list in `WorkerReport` needs `FailFast` and a maximum length, and every new kind of object
  belongs into `KEYS` in `report_reader.py`. See [ADR 0016](decisions/0016-checking-parser-answers.md).
- The checks of a report prove that it fits the file, not that it is right. Compare changes of the
  extraction with Python's `ast`, as the tests do.
- `symbols.py` must not use recursion, `node.children` or `node.parent`. The first two fail or need
  much memory with hostile files, and the last one is slow.
- The text of a module name in the source can be as long as the file. Read it once for each
  statement, and keep the check that names of one import statement do not overlap.
- A file above a symbol limit fails as a whole. Never return only a part of its symbols.
- Tree-sitter can set `has_error` without showing an error node, because it hides some tokens.
  Decide with `ParseReport.outcome`, not by searching for error nodes.
- Diagnostic codes are stable, like skip reasons. Never put source text into diagnostics or logs.
- The parser and its grammar are pinned exactly. Upgrade both together and measure again.
- The order of an ingestion, its lock and its recovery are in
  [ADR 0010](decisions/0010-atomic-ingestion-and-recovery.md). Change folders only through
  `RepositoryStorage`, and only while holding its `lock`. Take that file lock before
  `repository_lock`, everywhere. Never delete a `.lock` file.
- Only `repository_indexes` says which commit is indexed. Never conclude it from dates, IDs or existing
  chunks. A commit without files has a row too. See
  [ADR 0018](decisions/0018-storing-symbols-and-chunks.md).
- Only the indexed commit has symbols and chunks. Delete an index only through its row.
- Write rows of an index only through `BatchWriter`, which limits the rows and text of a batch. A new
  column with text from the repository belongs into `TEXT_COLUMNS`.
- In `chunks` and `definitions`, no index except the primary key may start with `file_id`. Otherwise
  PostgreSQL can check foreign keys very slowly.
- Everything after the fetch shares one `Deadline`, from `CODERAG_INDEX_TIMEOUT_SECONDS`. Check it before
  every new step that can take long. A database lock wait uses
  `CODERAG_DATABASE_CONNECT_TIMEOUT_SECONDS`, and one statement uses `CODERAG_FETCH_TIMEOUT_SECONDS`.
- A file that fails gets text chunks. `ParserProcessError` and errors of the chunker or the database end
  the ingestion, and nothing is stored.
- A file ID belongs to one file of one commit. Never use it to follow code across commits, and never
  put it into a chunk identity or a hash. See [ADR 0011](decisions/0011-stable-file-ids.md).
- Names of temporary folders are short, because Windows limits paths to 260 characters.
- The database design and its reasons are in [ADR 0009](decisions/0009-database-access-and-migrations.md).
- `read_files` returns `path_sha256`, calculated from the original path bytes. The ingestion code
  uses hexadecimal text for hashes, and the database stores 32 bytes.
- The URL constraint in the database has the same rules as `parse_repository_url`, and a test compares
  them. Change both together. Names with only dots are not valid.
- The development database uses port 5433 and its test server 5434, because other projects on the owner's
  machine use 5432. Qdrant uses 6333 and 6343.
- The image version in `compose.yaml` is pinned with its digest. CI starts the same test service.
- `read_files` yields one included or skipped file at a time, in the byte order of its path. A tiny
  hostile repository can list billions of paths, so the whole list is never kept in memory. If a
  limit is exceeded later, the caller must discard the files it already received.
- Skip reasons are the stable codes in `SkipReason`. They will be stored, so never rename or reuse
  one.
- Repeated or unsorted paths reject the repository, because Git never creates such a list.
- One path may have as many bytes as the file size limit. Only the path counts, not Git's details
  before it, and finished and unfinished records get the same check.
- Files with an unknown language are included and count towards the limits.
- Secret files are skipped through `CODERAG_EXCLUDED_FILES`, a JSON list where the last matching
  pattern decides.
- `fetch_repository` returns the full commit SHA with the path. Forty hexadecimal characters always
  mean a commit. Shortened SHAs and tags are not supported.
- An unknown branch or commit is recognized from Git's English error text. A test covers both, so
  a change in Git's wording is noticed.
- Fetching runs the installed Git program with an isolated environment. Limits are checked every
  0.1 seconds, and Git is stopped together with its child processes.
- The folder name of a repository is a hash, because names such as `aux` do not work on Windows.
- Repository URLs are checked against one allowed form, and the URL is rebuilt from its parts.
  Owner and repository names are stored in lowercase because GitHub ignores their letter case.
- URL validation errors never repeat the input, because it may contain a token.
- CI job names are required checks in the `Protect main` ruleset. Change both together.
- GitHub Actions are pinned to commit SHAs, and Gitleaks is verified with a checksum.
- The issue 6 pull request contains one deliberate failing commit and its revert. They prove that
  a failed check blocks merging.
- Bug fixes commit a failing test before the fix, as described in `CONTRIBUTING.md`.
- TypeScript stays on 6.0. The current `typescript-eslint` release supports only versions below
  6.1, so check its supported range before upgrading to TypeScript 7.
- The frontend uses npm and Node.js 26, the version it was tested with.
- Settings use the `CODERAG_` prefix. A test keeps `.env.example` in step with the settings class.
- mypy in strict mode checks types, because NFR-03 requires type checks.
- Technical decisions are in [decisions/](decisions/README.md). The most important new one is
  reading source from Git objects without a checkout (ADR 0008).
- `.gitattributes` stores and checks out text files with LF, because the owner's global Git
  setting converts line endings on Windows.
- Git rules live in `CONTRIBUTING.md` and other shared AI rules in `AGENTS.md`. `CLAUDE.md`
  imports both.
- The roadmap keeps all 131 tasks from the owner's original list. Later additions are marked
  **Added**.
- The issue 1 pull request was squash-merged before the merge-commit rule existed. It stays
  that way, because changing it would require rewriting history.
- Owner-approved changes to the original context are marked in `PROJECT_CONTEXT.md`.

## Checks

Run the [backend checks](../README.md#backend-checks) and
[frontend checks](../README.md#frontend-checks) as described in the README. The pull request reports the actual results.

## Verified facts (2026-12-27)

- GitHub serves renamed repositories under their old name without a redirect (tested 2026-12-29).
- GitHub serves a repository under any letter case without a redirect (tested 2026-12-29).
- Current releases of the main backend packages offer Python 3.12 wheels for Windows.
- `BAAI/bge-small-en-v1.5` has a 512-token limit and 384 dimensions.
- The MS MARCO reranker was trained on web search passages, not code. It has a 512-token limit.
- A commit can be fetched from GitHub by its SHA, and reading Git objects from a bare clone
  avoids line-ending conversion (tested 2026-12-28).
- Groq's deprecations page gives a shutdown date of 2026-08-16 for `llama-3.3-70b-versatile`
  and `llama-3.1-8b-instant`. Do not use them.

## Known limitations and open questions

- Nothing deletes the vectors of old builds yet, and nothing moves them to a new embedding model or schema version.
- Nothing limits how many requests to Qdrant run at once, and each one opens a connection. About 15,000 within a
  minute used up the network ports of Windows
  ([issue 54](https://github.com/AyushYadav-rgb477/coderag-intelligence/issues/54)). Solve this before an API can
  start ingestions or searches concurrently.
- Killing Qdrant during a write, and the accuracy of its vector index, were not tested.
- Threads that share one embedding model can wait for its lock longer than their deadline
  ([issue 52](https://github.com/AyushYadav-rgb477/coderag-intelligence/issues/52)). Solve this before anything embeds
  concurrently.
- Nothing limits how many ingestions of different repositories run at once. In the worst measured case, one
  needs about 790 MB. Ordinary repositories needed below 200 MiB. ADR 0017 and ADR 0018 have the parts.
- The time limit for indexing cannot interrupt a running step. ADR 0018 lists how long each can take.
- On Linux, a parser process keeps its highest memory until it ends.
- A valid file with unusual code near 1 MB can fail at the memory limit.
- CI runs on Linux only, so run the tests on Windows too when the memory limit changes.
- Chunking a hostile file of 1 MB can take 35 seconds in the application, and only the time limit for
  indexing follows it.
- The parser process is no security sandbox. It has the rights of the user.
- The Python grammar does not know the newest syntax, such as `lazy import`, and an unclosed bracket
  can hide the definition after it.
- The accuracy of symbols in files with syntax errors was not measured. Wrong names are possible, for
  example after an unfinished import. ADR 0013 lists the known cases.
- Kinds of methods come from the names of decorators, so custom decorators are not recognized.
- Metadata of older commits stays in the database, but only the last ingested commit has its files on
  the disk, its symbols and its chunks.
- The data folder must be on a local disk, and must not be shared by two machines or two databases.
- If the network to the database fails silently, the client can wait longer than the statement limit,
  because PostgreSQL enforces that limit. This does not affect a local database.
- On Windows, a very long `CODERAG_DATA_DIR` makes Git fail with "Filename too long".
- A path that is not UTF-8 is recorded with `\xNN` text, so two paths can look the same. Their
  `path_hash` differs.
- The development database user is a PostgreSQL superuser. M13 must use a limited user.
- Files are classified by name. Source code inside `build`, `dist`, `target` or `vendor` is skipped,
  `.h` is always C, and generated code with an ordinary name is included.
- A secret inside an ordinary source file is not detected.
- `django/django` is rejected by the 5,000-file limit (tested 2026-12-31). About 2,100 of its first
  5,000 included files have an unknown language.
- Each repository has one stored copy. Fetching another commit replaces it, so decide how to keep
  two commits before M8 compares them.
- GitHub can serve a fork's commit through the original repository's URL, so a fetched SHA is not
  proof that the commit is on one of its branches.
- A renamed repository can be stored twice, once under each name.
- Groq's free-tier limits are unconfirmed. Its documentation pages gave conflicting numbers,
  so the owner needs to check the account's limits page before a model is chosen.
- Local LLM speed on the owner's CPU-only machine has not been measured.
- Free cloud hosting for the full stack has not been verified.

## Decisions requiring owner approval

- Review and merge of the issue 47 pull request.
- In issue 48: the proposal in [ADR 0021](decisions/0021-publishing-vectors.md), with a separate time limit
  for embedding. The 600 seconds for indexing are not enough for it. Also whether writing vectors is repeated
  after an error.
- Whether SVG files should be indexed. They were 31% of the tokens of FastAPI.
- Before any API can start an ingestion: how many may run at once, and what happens to further requests.
- The interface sketch in the original plan shows an Evaluation page, but the task list does
  not include one. It is not in the roadmap unless the owner adds it.

## Recommended next task

After issue 47 is merged, show the owner a plan for issue 48, storing vectors during the ingestion. Issues 35, 38
and 52 are separate and still open.

A small follow-up from the review of issue 45 has no issue yet: `_is_folder` in `embeddings/download.py` should
check for a link before it calls `is_dir`, which follows links. The result is the same today.

## Review requirements

- Verify correctness and check the issue's acceptance criteria.
- Review security, edge cases and test coverage.
- Identify inconsistencies with the documented architecture and decisions.
- Do not introduce unrelated changes.
