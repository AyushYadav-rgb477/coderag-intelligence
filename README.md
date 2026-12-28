# CodeRAG Intelligence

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

### Checks

Run these from `backend`:

| Check | Command |
|---|---|
| Tests | `uv run pytest` |
| Lint | `uv run ruff check` |
| Formatting | `uv run ruff format --check` |
| Types | `uv run mypy` |

The tests need no GPU, API key or network access. `uv run ruff format` fixes formatting.

## Documentation

- [Project context](docs/PROJECT_CONTEXT.md)
- [Requirements](docs/REQUIREMENTS.md)
- [Architecture](docs/ARCHITECTURE.md) and [decisions](docs/decisions/README.md)
- [Evaluation plan](docs/EVALUATION.md)
- [Contributing](CONTRIBUTING.md)

## License

[MIT](LICENSE). Dependencies, models and indexed repositories keep their own licenses.
