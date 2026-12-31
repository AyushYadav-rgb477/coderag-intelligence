# Development Handoff

Context for the next assistant or account. Read [AGENTS.md](../AGENTS.md) first.
Replace outdated content here instead of appending a history.

## Current project state

- **Milestone:** M1, repository ingestion (sixth and last issue)
- **Issue:** [Issue 20, store ingestion metadata](https://github.com/AyushYadav-rgb477/coderag-intelligence/issues/20)
- **Branch:** `feat/ingestion-metadata`
- **Base commit on `main`:** `679009a658de71609f0491f5ca8d83b98cdbcfdc`
- **Latest commit and working tree:** run `git log -1` and `git status`
- **Application code:** backend settings (`backend/app/config.py`), repository URL validation,
  the complete ingestion with its command line
  (`backend/app/ingestion/`), database tables and migrations (`backend/app/database/`), and a
  frontend starting page (`frontend/src/App.tsx`)

## Completed work

- M0 is complete, and its milestone is closed. See [PROGRESS.md](PROGRESS.md).
- Created the M1 issues, 15 to 20, in the order they should be done.
- Merged repository URL validation (issue 15).
- Merged safe fetching into bare storage (issue 16).
- Merged branch and commit selection (issue 17).
- Merged file filtering and language detection (issue 18).
- Merged the development database, the three ingestion tables and their migration (issue 19).
- Connected the ingestion steps and stored their metadata for issue 20.

## Modified files

In `backend/app/ingestion/`: `pipeline.py`, `repository_storage.py` and `__main__.py` are new, and
`repository_fetch.py` and `repository_files.py` changed. Also `backend/app/database/ingestion.py`,
`backend/app/database/engine.py`, `backend/app/config.py`, the backend tests, `.env.example`,
`README.md`, and in `docs/`: ADR 0010 with its index, `ARCHITECTURE.md`, `REQUIREMENTS.md`,
`PROGRESS.md` and `HANDOFF.md`.

## Implementation decisions

- The order of an ingestion, its lock and its recovery are in
  [ADR 0010](decisions/0010-atomic-ingestion-and-recovery.md). Change folders only through
  `RepositoryStorage`, and only while holding `repository_lock`.
- No new time limits were added. A database lock wait uses `CODERAG_DATABASE_CONNECT_TIMEOUT_SECONDS`,
  and one statement uses `CODERAG_FETCH_TIMEOUT_SECONDS`. Storing files counts towards the reading
  time limit, because `read_files` includes the time of its caller.
- Names of temporary folders are short, because Windows limits paths to 260 characters.
- The database design and its reasons are in [ADR 0009](decisions/0009-database-access-and-migrations.md).
- `read_files` returns `path_sha256`, calculated from the original path bytes. The ingestion code
  uses hexadecimal text for hashes, and the database stores 32 bytes.
- The URL constraint in the database has the same rules as `parse_repository_url`, and a test compares
  them. Change both together. Names with only dots are not valid.
- The development database uses port 5433 and the test server 5434, because other projects on the
  owner's machine use 5432.
- The image version in `compose.yaml` is pinned with its digest. CI starts the same test service.
- `read_files` yields one included or skipped file at a time, in the byte order of its path. A tiny
  hostile repository can list billions of paths, so the whole list is never kept in memory. If a
  limit is exceeded later, the caller must discard the files it already received.
- Skip reasons are the stable codes in `SkipReason`. They will be stored, so never rename or reuse
  one.
- Repeated or unsorted paths reject the repository, because Git never creates such a list.
- Reading files uses `CODERAG_FETCH_TIMEOUT_SECONDS` again as its own time limit. This includes the
  time the caller spends on each file. The owner approved this on 2026-12-31.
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

- **Open problem in issue 20:** if the database session ends while folders are being replaced, the
  advisory lock is lost and a second ingestion can change the same folders. An operating system file
  lock was proposed to the owner. See [ADR 0010](decisions/0010-atomic-ingestion-and-recovery.md).
- File IDs change when a commit is ingested again. Evaluate upserts before M2 refers to files.
- Metadata of older commits stays in the database, but only the last ingested commit has its files on
  the disk.
- Two databases must not share one data folder, because the lock belongs to one database.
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

- The file lock for issue 20, described under the known limitations.
- Review and merge of the issue 20 pull request, and then closing the M1 milestone.
- The interface sketch in the original plan shows an Evaluation page, but the task list does
  not include one. It is not in the roadmap unless the owner adds it.

## Recommended next task

After issue 20 is merged and the owner closes M1, plan M2, parsing and chunking, and create its issues
from [ROADMAP.md](ROADMAP.md). Decide first whether file rows need stable IDs.

## Review requirements

- Verify correctness and check the issue's acceptance criteria.
- Review security, edge cases and test coverage.
- Identify inconsistencies with the documented architecture and decisions.
- Do not introduce unrelated changes.
