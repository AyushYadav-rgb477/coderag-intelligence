# Development Handoff

Context for the next assistant or account. Read [AGENTS.md](../AGENTS.md) first.
Replace outdated content here instead of appending a history.

## Current project state

- **Milestone:** M0, project foundation (last issue)
- **Issue:** [Issue 6, CI and GitHub workflow](https://github.com/AyushYadav-rgb477/coderag-intelligence/issues/6)
- **Branch:** `ci/github-workflow`
- **Base commit on `main`:** `776b7a78f736d827b91b729689bd9018957c7de4`
- **Latest commit and working tree:** run `git log -1` and `git status`
- **Application code:** backend settings (`backend/app/config.py`) and a frontend starting page
  (`frontend/src/App.tsx`)

## Completed work

- Created the bootstrap commit with the MIT License and `.gitignore`.
- Made the repository public.
- Protected `main`: pull requests required, no deletion, no bypass.
- Allowed merge commits only, and blocked force pushes on every branch.
- Created milestones M0 to M14, including M6.5, and the first six M0 issues.
- Merged the shared context files (issue 1).
- Merged the Git and GitHub workflow rules (issue 8).
- Merged the requirements, roadmap and evaluation plan (issue 2).
- Merged the architecture document and eight decision records (issue 3).
- Merged the Python 3.12 backend project with typed settings and tests (issue 4).
- Merged the React frontend project with a starting page and tests (issue 5).
- Added CI, required checks, and issue and pull request templates for issue 6.

## Modified files

`.github/`, `CONTRIBUTING.md`, `README.md`, `docs/PROJECT_CONTEXT.md`, `docs/PROGRESS.md` and
`docs/HANDOFF.md`.

## Implementation decisions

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

- Current releases of the main backend packages offer Python 3.12 wheels for Windows.
- `BAAI/bge-small-en-v1.5` has a 512-token limit and 384 dimensions.
- The MS MARCO reranker was trained on web search passages, not code. It has a 512-token limit.
- A commit can be fetched from GitHub by its SHA, and reading Git objects from a bare clone
  avoids line-ending conversion (tested 2026-12-28).
- Groq's deprecations page gives a shutdown date of 2026-08-16 for `llama-3.3-70b-versatile`
  and `llama-3.1-8b-instant`. Do not use them.

## Known limitations and open questions

- Groq's free-tier limits are unconfirmed. Its documentation pages gave conflicting numbers,
  so the owner needs to check the account's limits page before a model is chosen.
- Local LLM speed on the owner's CPU-only machine has not been measured.
- Free cloud hosting for the full stack has not been verified.
- GitHub's own secret scanning and push protection are off. Gitleaks scans in CI, but only after
  a push. The owner has not decided whether to turn the GitHub features on.

## Decisions requiring owner approval

- Review and merge of the issue 6 pull request.
- Whether to turn on GitHub secret scanning and push protection.
- The interface sketch in the original plan shows an Evaluation page, but the task list does
  not include one. It is not in the roadmap unless the owner adds it.

## Recommended next task

After issue 6 is merged, confirm that M0 is complete and close its milestone. Then create the M1
issues from the [roadmap](ROADMAP.md#m1-repository-ingestion-and-postgresql-metadata).

## Review requirements

- Verify correctness and check the issue's acceptance criteria.
- Review security, edge cases and test coverage.
- Identify inconsistencies with the documented architecture and decisions.
- Do not introduce unrelated changes.
