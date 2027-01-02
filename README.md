# CodeRAG Intelligence

[![CI](https://github.com/AyushYadav-rgb477/coderag-intelligence/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/AyushYadav-rgb477/coderag-intelligence/actions/workflows/ci.yml)

An open-source platform for understanding codebases. It will index public GitHub repositories
and answer questions about them with file and line-level citations, using hybrid retrieval,
static code analysis and large language models.

> **Status:** early development. A command can index the files, symbols and chunks of a repository, but
> nothing can answer questions yet. See [progress](docs/PROGRESS.md) and the [roadmap](docs/ROADMAP.md).

## Backend setup

You need [Git](https://git-scm.com/) and [uv](https://docs.astral.sh/uv/). uv downloads Python
3.12 for this project if it is missing, and does not change other Python installations.

Run these commands in PowerShell from the project root:

```powershell
cd backend
uv sync --locked
```

Settings are optional, except the password for the [database](#database). To change them, copy the
example file and edit the copy:

```powershell
Copy-Item ..\.env.example ..\.env
```

### Database

You need [Docker Desktop](https://www.docker.com/products/docker-desktop/), and it must be running.
Run these commands from `backend`.

1. Create a random password:

   ```powershell
   [guid]::NewGuid().ToString("N")
   ```

2. Open `.env` and put the password after `CODERAG_DATABASE_PASSWORD=`:

   ```powershell
   notepad ..\.env
   ```

3. Start PostgreSQL and wait until it is ready:

   ```powershell
   docker compose up --detach --wait
   ```

4. Create or update the tables, then show the current version:

   ```powershell
   uv run alembic upgrade head
   uv run alembic current
   ```

The database accepts connections only from your computer, on port 5433. If another program uses that
port, change `CODERAG_DATABASE_PORT`. The password is set when the database is created, so changing
it in `.env` later does not change it in the database.

| Task | Command |
|---|---|
| Stop the database and keep its data | `docker compose down` |
| Undo the last migration, **which deletes the data in its tables** | `uv run alembic downgrade -1` |
| Create a migration after changing the models | `uv run alembic revision --autogenerate --rev-id 0003 -m "description"` |

Alembic does not detect changed check constraints. Add those to the migration by hand. A test
compares the result with the models.

### Qdrant

Qdrant stores the vectors. Nothing uses it yet except its tests, so you can skip this step for now.
Everything else works without it and without its key. Run these commands from `backend`.

1. Create a random key with the command from step 1 above, and put it after `CODERAG_QDRANT_API_KEY=` in
   `.env`. Use another value than the database password.

2. Start Qdrant and wait until it is ready. The first time, this downloads 77 MB:

   ```powershell
   docker compose up --detach --wait qdrant
   ```

It accepts connections only from your computer, on port 6333. If another program uses that port, change
`CODERAG_QDRANT_PORT`. If it does not start, `docker compose logs qdrant` shows the reason, such as a missing key.
To use a new key, change it in `.env` and run the command again.

`docker compose down` also stops Qdrant and keeps its data. **With `--volumes` it deletes the data of Qdrant and
PostgreSQL.**

### Ingest a repository

Start the database and create its tables first. Then run this from `backend`:

```powershell
uv run python -m app.ingestion https://github.com/pallets/flask
```

This fetches the latest commit of the default branch and indexes it: it stores the files, the symbols of
Python files, and chunks of all files. It prints the commit, what was stored, and why other files were
skipped. To choose a branch or a full commit SHA, add `--ref main`. After pulling a new version of this
project, run `uv run alembic upgrade head` first.

Only the commit that was indexed last has symbols and chunks. Indexing it again, or indexing another
commit, replaces them. Older commits keep only their file metadata.

A file that cannot be parsed does not stop the ingestion. It is stored as plain text chunks without
symbols, and a line that starts with `Warning` tells how many files this affects and why. Files with syntax
errors, and very large files whose code is split at lines, get such a line too.

Indexing stops after `CODERAG_INDEX_TIMEOUT_SECONDS`, 600 by default. Nothing is stored then, and the index
from before stays. Repositories with many large documents take longest.

An ingestion is stored completely or not at all. The exit code is 0 for success, 1 for an error, 2 for
wrong arguments and 3 if the database connection broke and the result is not known.

**After a crash or exit code 3:** start the database and run the same command again. It first settles
the interrupted ingestion. Do not delete files in `.data/repositories` yourself, because a
`.previous.git` folder can be the only good copy. The empty `.lock` files are normal and stay there.

If the command says that a `.pending.json` file is damaged, or that the result of an interrupted
ingestion cannot be determined, both copies are still there. First check that the settings point to
the database that was used before, and try again. If that does not help, stop all ingestions. Then
delete that file and the folders in `.data/repositories` whose names start with the same characters,
but not the `.lock` file, and ingest the repository again. This loses only downloaded copies, which are fetched again.

Keep the data folder (`CODERAG_DATA_DIR`) on a local disk. Locks are not reliable on network drives.

### Download the embedding model

The embedding model turns text into vectors. Nothing uses it yet except its tests, so you can skip this
step for now. Run this from `backend`:

```powershell
uv run python -m app.embeddings download
```

This downloads 134 MB from [Hugging Face](https://huggingface.co/BAAI/bge-small-en-v1.5) into
`.data/models` and compares every file with a checksum in this project. It needs no account, so ignore the
warning about a missing `HF_TOKEN`. Afterwards the model works without a network, and nothing else downloads
it. Git ignores the files.

The download stops after 15 minutes. After that, or after any other interruption, run the command again. It
keeps complete files and starts an incomplete one from its beginning. The command also repairs a damaged
model. **It deletes everything else in the model's folder**, so do not keep your own files there.

### Backend checks

Run these from `backend`:

| Check | Command |
|---|---|
| Tests | `uv run pytest` |
| Lint | `uv run ruff check` |
| Formatting | `uv run ruff format --check` |
| Types | `uv run mypy` |

The tests need no GPU, API key or network access. `uv run ruff format` fixes formatting.

Tests with the real embedding model are skipped unless you downloaded it. CI always skips them, so run
them yourself after every change to the model, its packages or the tokenizer:

```powershell
uv run pytest -m real_model
```

Tests of the database and of Qdrant are skipped unless you start the test servers and set their
addresses. These servers are separate from those for development and keep their data in memory. Their
passwords are not secret. Compose reads the whole file, so `.env` must contain the database password first.

```powershell
docker compose --profile test up --detach --wait postgres-test qdrant-test
$env:CODERAG_TEST_DATABASE_URL = "postgresql+psycopg://postgres:test@127.0.0.1:5434/postgres"
$env:CODERAG_TEST_QDRANT_PORT = "6343"
uv run pytest
```

To stop only the test servers, run `docker compose --profile test down postgres-test qdrant-test`.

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

[MIT](LICENSE). Dependencies, models and indexed repositories keep their own licenses. The embedding
model has the MIT license. The included tokenizer has [its own licenses](backend/app/chunking/bge_tokenizer/README.md).
