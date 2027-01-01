# Progress

Milestone summaries only. Task status is in
[GitHub Issues](https://github.com/AyushYadav-rgb477/coderag-intelligence/issues), and
milestone completion is in
[GitHub Milestones](https://github.com/AyushYadav-rgb477/coderag-intelligence/milestones?state=all).

**Last-updated commit:** `61491774feed670d6100e5a480a7d6700ba0af88`

This is the latest `main` commit that the summaries below take into account. A file cannot
contain the SHA of its own commit, so it is normally older than the commit that edits it.

## Summary

| Milestone | Summary |
|---|---|
| [M0: Project Foundation](https://github.com/AyushYadav-rgb477/coderag-intelligence/milestone/1) | Complete. The repository is bootstrapped and `main` is protected. Shared AI context, workflow rules, requirements, roadmap, evaluation plan and architecture are documented. The backend and frontend projects are set up, and CI checks every pull request. |
| [M1: Repository Ingestion](https://github.com/AyushYadav-rgb477/coderag-intelligence/milestone/2) | Complete. Repository URLs are validated, and a chosen branch or commit is fetched into bare storage with time and size limits. Its source files are selected with a language, and skipped files get a reason. A command stores the metadata of one commit in PostgreSQL, completely or not at all, and recovers from interruptions. |
| [M2: Parsing and Chunking](https://github.com/AyushYadav-rgb477/coderag-intelligence/milestone/3) | In progress. The work is split into issues 27 to 32, 36 and 40. File rows keep their IDs when a commit is ingested again, so that symbols and chunks can refer to them. Python files can be parsed in an isolated process that survives crashes, hangs and syntax errors, and that has a memory limit. Their definitions, imports and module-level names are extracted with exact source ranges, and turned into chunks with stable identities and hashes. No chunk exceeds the token limit of the embedding model. A wrong answer of the parser process is rejected with little memory. The ingestion stores the symbols and chunks of the latest indexed commit in PostgreSQL, completely or not at all, and reports files that could not be parsed. |

M3 to M14, including M6.5, have not started. Their tasks are in
[ROADMAP.md](ROADMAP.md).
