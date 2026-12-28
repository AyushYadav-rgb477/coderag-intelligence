# Development Handoff

Context for the next assistant or account. Read [AGENTS.md](../AGENTS.md) first.
Replace outdated content here instead of appending a history.

## Current project state

- **Milestone:** M0, project foundation
- **Issue:** [Issue 1, shared AI context](https://github.com/AyushYadav-rgb477/coderag-intelligence/issues/1)
- **Branch:** `docs/shared-ai-context`
- **Base commit on `main`:** `424a8139236ef4ff1b8c817a1fbd502ad62af5c7`
- **Latest commit and working tree:** run `git log -1` and `git status`
- **Application code:** none yet

## Completed work

- Created the bootstrap commit with the MIT License and `.gitignore`.
- Made the repository public.
- Protected `main`: pull requests required, no force pushes, no deletion, no bypass.
- Created milestones M0 to M14, including M6.5, and the six M0 issues.
- Wrote the shared context files for issue 1.

## Modified files

`.gitattributes`, `AGENTS.md`, `CLAUDE.md`, `docs/PROJECT_CONTEXT.md`, `docs/PROGRESS.md` and
`docs/HANDOFF.md`.

## Implementation decisions

- `.gitattributes` stores and checks out text files with LF, because the owner's global Git
  setting converts line endings on Windows.
- Shared rules live only in `AGENTS.md`. `CLAUDE.md` imports them.
- Owner-approved changes to the original context are marked in `PROJECT_CONTEXT.md`.

## Checks

This issue contains documentation only, so there are no automated tests. The pull request
reports the checks that were run on links, line endings and committed content.

## Verified facts (2026-12-27)

- Current releases of the main backend packages offer Python 3.12 wheels for Windows.
- `BAAI/bge-small-en-v1.5` has a 512-token limit and 384 dimensions.
- The MS MARCO reranker was trained on web search passages, not code.
- Groq's deprecations page gives a shutdown date of 2026-08-16 for `llama-3.3-70b-versatile`
  and `llama-3.1-8b-instant`. Do not use them.

## Known limitations and open questions

- Groq's free-tier limits are unconfirmed. Its documentation pages gave conflicting numbers,
  so the owner needs to check the account's limits page before a model is chosen.
- Local LLM speed on the owner's CPU-only machine has not been measured.
- Free cloud hosting for the full stack has not been verified.
- CI checks are not required on `main` until issue 6 adds them.
- GitHub secret scanning and push protection are off. Issue 6 covers this decision.

## Decisions requiring owner approval

- Review and merge of the issue 1 pull request.

## Recommended next task

After issue 1 is merged, start
[Issue 2, requirements, roadmap and evaluation plan](https://github.com/AyushYadav-rgb477/coderag-intelligence/issues/2).

## Review requirements

- Verify correctness and check the issue's acceptance criteria.
- Review security, edge cases and test coverage.
- Identify inconsistencies with the documented architecture and decisions.
- Do not introduce unrelated changes.
