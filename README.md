# CodeRAG Intelligence

[![CI](https://github.com/AyushYadav-rgb477/coderag-intelligence/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/AyushYadav-rgb477/coderag-intelligence/actions/workflows/ci.yml)

An open-source platform for understanding codebases. It will index public GitHub repositories
and answer questions about them with file and line-level citations, using hybrid retrieval,
static code analysis and large language models.

> **Status:** early development. The project foundation is in progress, and there is no usable
> application yet. See [progress](docs/PROGRESS.md) and the [roadmap](docs/ROADMAP.md).

## Backend setup

You need [Git](https://git-scm.com/) and [uv](https://docs.astral.sh/uv/). uv downloads Python
3.12 for this project if it is missing, and does not change other Python installations.

Run these commands in PowerShell from the project root:

```powershell
cd backend
uv sync --locked
```

Settings are optional. To change them, copy the example file and edit the copy:

```powershell
Copy-Item ..\.env.example ..\.env
```

### Backend checks

Run these from `backend`:

| Check | Command |
|---|---|
| Tests | `uv run pytest` |
| Lint | `uv run ruff check` |
| Formatting | `uv run ruff format --check` |
| Types | `uv run mypy` |

The tests need no GPU, API key or network access. `uv run ruff format` fixes formatting.

## Frontend setup

You need [Node.js](https://nodejs.org/) 26.2 or a later 26 release.

Run these commands in PowerShell from the project root:

```powershell
cd frontend
npm ci
npm run dev
```

Then open <http://localhost:5173>. Press `Ctrl+C` to stop the server. If PowerShell says that
running scripts is disabled, use `npm.cmd` instead of `npm`.

### Frontend checks

Run these from `frontend`:

| Check | Command |
|---|---|
| Tests | `npm test` |
| Lint | `npm run lint` |
| Types | `npm run typecheck` |
| Production build | `npm run build` |

## Documentation

- [Project context](docs/PROJECT_CONTEXT.md)
- [Requirements](docs/REQUIREMENTS.md)
- [Architecture](docs/ARCHITECTURE.md) and [decisions](docs/decisions/README.md)
- [Evaluation plan](docs/EVALUATION.md)
- [Contributing](CONTRIBUTING.md)

## License

[MIT](LICENSE). Dependencies, models and indexed repositories keep their own licenses.
