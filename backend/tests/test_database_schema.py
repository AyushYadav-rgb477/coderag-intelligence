"""Tests for the migrations and the constraints of the ingestion tables."""

import hashlib
from collections.abc import Callable, Iterator
from typing import Any

import psycopg
import pytest
from alembic import command
from database_helpers import migrate
from sqlalchemy import Connection, Engine, delete, func, insert, inspect, select, text, update
from sqlalchemy.exc import IntegrityError

from app.chunking.chunks import ChunkKind
from app.chunking.splitter import SplitPlace
from app.database.models import (
    Base,
    ChunkDefinition,
    ChunkSpan,
    Commit,
    DefinitionDecorator,
    File,
    FileChunk,
    FileDefinition,
    FileDiagnostic,
    FileImport,
    FileModuleName,
    IndexedFile,
    Repository,
    RepositoryIndex,
)
from app.ingestion.file_filter import SkipReason
from app.ingestion.repository_url import InvalidRepositoryURLError, parse_repository_url
from app.parsers.report import DefinitionKind, DiagnosticCode, ModuleNameKind

TABLES = {
    "repositories",
    "commits",
    "files",
    "repository_indexes",
    "indexed_files",
    "diagnostics",
    "definitions",
    "definition_decorators",
    "imports",
    "module_names",
    "chunks",
    "chunk_spans",
    "chunk_definitions",
}
URL = "https://github.com/owner/name"
SHA = "a" * 40
DIGEST = hashlib.sha256(b"content").digest()

INCLUDED: dict[str, Any] = {
    "path": "main.py",
    "path_hash": hashlib.sha256(b"main.py").digest(),
    "language": "python",
    "size_bytes": 7,
    "content_hash": DIGEST,
    "line_count": 1,
}
SKIPPED: dict[str, Any] = {
    "path": "image.png",
    "path_hash": hashlib.sha256(b"image.png").digest(),
    "skip_reason": "binary",
}


def schema(engine: Engine) -> set[tuple[str, ...]]:
    """Describe all columns, constraints and indexes as PostgreSQL stores them."""
    queries = [
        """
        SELECT 'column', table_name, column_name, data_type, is_nullable,
            coalesce(column_default, ''), is_identity, coalesce(identity_generation, '')
        FROM information_schema.columns
        WHERE table_schema = 'public' AND table_name <> 'alembic_version'
        """,
        """
        SELECT 'constraint', conrelid::regclass::text, conname, pg_get_constraintdef(oid)
        FROM pg_constraint
        WHERE connamespace = 'public'::regnamespace
            AND conrelid::regclass::text <> 'alembic_version'
        """,
        """
        SELECT 'index', tablename, indexname, indexdef
        FROM pg_indexes
        WHERE schemaname = 'public' AND tablename <> 'alembic_version'
        """,
    ]
    with engine.connect() as connection:
        return {tuple(row) for query in queries for row in connection.execute(text(query))}


@pytest.fixture(scope="session")
def migrated(new_database: Callable[[], Engine]) -> Engine:
    engine = new_database()
    migrate(engine, command.upgrade, "head")
    return engine


@pytest.fixture
def connection(migrated: Engine) -> Iterator[Connection]:
    """A connection whose changes are undone after the test."""
    with migrated.connect() as connection:
        yield connection
        connection.rollback()


@pytest.fixture
def commit_id(connection: Connection) -> int:
    return add_commit(connection, add_repository(connection))


def add_repository(connection: Connection, url: str = URL) -> int:
    statement = insert(Repository).values(url=url).returning(Repository.id)
    return connection.execute(statement).scalar_one()


def add_commit(connection: Connection, repository_id: int, sha: str = SHA) -> int:
    statement = insert(Commit).values(repository_id=repository_id, commit_sha=sha)
    return connection.execute(statement.returning(Commit.id)).scalar_one()


def diagnostics(error: IntegrityError) -> psycopg.errors.Diagnostic:
    assert isinstance(error.orig, psycopg.Error)
    return error.orig.diag


def assert_rejected(
    connection: Connection, model: type[Base], values: dict[str, Any], constraint: str
) -> None:
    with pytest.raises(IntegrityError) as error, connection.begin_nested():
        connection.execute(insert(model).values(values))
    assert diagnostics(error.value).constraint_name == constraint


def test_upgrade_downgrade_and_upgrade_again(new_database: Callable[[], Engine]) -> None:
    engine = new_database()
    assert inspect(engine).get_table_names() == []

    migrate(engine, command.upgrade, "head")
    first = schema(engine)
    assert set(inspect(engine).get_table_names()) == TABLES | {"alembic_version"}

    migrate(engine, command.downgrade, "base")
    assert inspect(engine).get_table_names() == ["alembic_version"]
    assert schema(engine) == set()

    migrate(engine, command.upgrade, "head")
    assert schema(engine) == first


def test_migrations_match_the_models(migrated: Engine, new_database: Callable[[], Engine]) -> None:
    from_models = new_database()
    Base.metadata.create_all(from_models)

    # Alembic does not compare check constraints, so compare what PostgreSQL stored as well.
    migrate(migrated, command.check)
    assert schema(migrated) == schema(from_models)


def test_schema_comparison_notices_a_changed_check(new_database: Callable[[], Engine]) -> None:
    engine = new_database()
    migrate(engine, command.upgrade, "head")
    before = schema(engine)

    with engine.begin() as connection:
        name = "ck_files_size_not_negative"
        connection.execute(text(f"ALTER TABLE files DROP CONSTRAINT {name}"))
        connection.execute(text(f"ALTER TABLE files ADD CONSTRAINT {name} CHECK (size_bytes > 0)"))

    assert schema(engine) != before


def test_included_and_skipped_files_are_stored(connection: Connection, commit_id: int) -> None:
    connection.execute(insert(File).values(commit_id=commit_id, **INCLUDED))
    connection.execute(insert(File).values(commit_id=commit_id, **SKIPPED))

    rows = connection.execute(select(File.path, File.skip_reason).order_by(File.path)).all()

    assert [tuple(row) for row in rows] == [("image.png", "binary"), ("main.py", None)]


def test_empty_file_is_accepted(connection: Connection, commit_id: int) -> None:
    values = INCLUDED | {"size_bytes": 0, "line_count": 0}
    connection.execute(insert(File).values(commit_id=commit_id, **values))


@pytest.mark.parametrize("reason", SkipReason)
def test_every_skip_reason_is_accepted(
    reason: SkipReason, connection: Connection, commit_id: int
) -> None:
    values = SKIPPED | {"skip_reason": reason.value}
    connection.execute(insert(File).values(commit_id=commit_id, **values))


def test_repository_url_is_unique(connection: Connection) -> None:
    add_repository(connection)

    assert_rejected(connection, Repository, {"url": URL}, "uq_repositories_url")


@pytest.mark.parametrize(
    "url",
    [
        "",
        "https://github.com/Owner/name",
        "http://github.com/owner/name",
        "https://github.com/owner/name/",
        "https://github.com/owner/name\n",
        "https://example.com/https://github.com/owner/name",
        "https://githubxcom/owner/name",
    ],
)
def test_url_must_be_normalized(url: str, connection: Connection) -> None:
    assert_rejected(connection, Repository, {"url": url}, "ck_repositories_normalized_url")


@pytest.mark.parametrize(
    ("path", "accepted"),
    [
        ("owner/name", True),
        ("owner/.github", True),
        ("owner/name.github.io", True),
        ("owner/name.git.", True),
        ("owner/namegit", True),
        ("a" * 39 + "/" + "b" * 100, True),
        ("owner/name.git", False),
        ("owner/name.git.git", False),
        ("owner/.git", False),
        ("owner/.", False),
        ("owner/..", False),
        ("owner/...", False),
        ("a" * 40 + "/name", False),
        ("owner/" + "b" * 101, False),
        ("-owner/name", False),
        ("own.er/name", False),
        ("owner/", False),
        ("/name", False),
        ("owner/name/extra", False),
    ],
)
def test_url_rules_match_the_parser(path: str, accepted: bool, connection: Connection) -> None:
    url = f"https://github.com/{path}"
    try:
        canonical = parse_repository_url(url).url == url
    except InvalidRepositoryURLError:
        canonical = False
    assert canonical is accepted

    if accepted:
        add_repository(connection, url)
    else:
        assert_rejected(connection, Repository, {"url": url}, "ck_repositories_normalized_url")


def test_commit_is_unique_within_its_repository(connection: Connection) -> None:
    first = add_repository(connection)
    second = add_repository(connection, "https://github.com/owner/other")
    add_commit(connection, first)
    add_commit(connection, first, "b" * 40)
    add_commit(connection, second)

    values = {"repository_id": first, "commit_sha": SHA}
    assert_rejected(connection, Commit, values, "uq_commits_repository_id_commit_sha")


@pytest.mark.parametrize("sha", ["", "a" * 39, "a" * 41, "A" * 40, "g" * 40, "a" * 40 + "\n"])
def test_commit_sha_must_be_complete(sha: str, connection: Connection) -> None:
    values = {"repository_id": add_repository(connection), "commit_sha": sha}
    assert_rejected(connection, Commit, values, "ck_commits_full_commit_sha")


def test_path_hash_is_unique_within_its_commit(connection: Connection) -> None:
    repository = add_repository(connection)
    first = add_commit(connection, repository)
    second = add_commit(connection, repository, "b" * 40)
    for commit in (first, second):
        connection.execute(insert(File).values(commit_id=commit, **INCLUDED))

    # The skipped file has another path text but the same hash.
    values = SKIPPED | {"commit_id": first, "path_hash": INCLUDED["path_hash"]}
    assert_rejected(connection, File, values, "uq_files_commit_id_path_hash")


def test_paths_with_the_same_text_are_told_apart(connection: Connection, commit_id: int) -> None:
    for raw in (b"\xff.png", b"\\xff.png"):
        values = SKIPPED | {"path": "\\xff.png", "path_hash": hashlib.sha256(raw).digest()}
        connection.execute(insert(File).values(commit_id=commit_id, **values))

    assert connection.execute(select(func.count()).select_from(File)).scalar_one() == 2


def test_very_long_path_is_accepted(connection: Connection, commit_id: int) -> None:
    # PostgreSQL could not index this text itself.
    values = SKIPPED | {"path": "".join(f"{number}/" for number in range(100_000))}
    connection.execute(insert(File).values(commit_id=commit_id, **values))


@pytest.mark.parametrize(
    ("change", "constraint"),
    [
        ({"path": ""}, "ck_files_path_not_empty"),
        ({"path_hash": b""}, "ck_files_path_hash_length"),
        ({"path_hash": DIGEST[:31]}, "ck_files_path_hash_length"),
        ({"path_hash": DIGEST + b"a"}, "ck_files_path_hash_length"),
        ({"content_hash": DIGEST[:31]}, "ck_files_content_hash_length"),
        ({"content_hash": DIGEST + b"a"}, "ck_files_content_hash_length"),
        ({"size_bytes": -1}, "ck_files_size_not_negative"),
        ({"line_count": -1}, "ck_files_line_count_not_negative"),
        ({"language": ""}, "ck_files_language_not_empty"),
        ({"language": None}, "ck_files_included_or_skipped"),
        ({"size_bytes": None}, "ck_files_included_or_skipped"),
        ({"content_hash": None}, "ck_files_included_or_skipped"),
        ({"line_count": None}, "ck_files_included_or_skipped"),
        ({"skip_reason": "binary"}, "ck_files_included_or_skipped"),
    ],
)
def test_invalid_included_file_is_rejected(
    change: dict[str, Any], constraint: str, connection: Connection, commit_id: int
) -> None:
    values = INCLUDED | {"commit_id": commit_id} | change
    assert_rejected(connection, File, values, constraint)


@pytest.mark.parametrize(
    ("change", "constraint"),
    [
        ({"skip_reason": None}, "ck_files_included_or_skipped"),
        ({"skip_reason": "other"}, "ck_files_known_skip_reason"),
        ({"skip_reason": ""}, "ck_files_known_skip_reason"),
        ({"skip_reason": "BINARY"}, "ck_files_known_skip_reason"),
        ({"language": "python"}, "ck_files_included_or_skipped"),
        ({"size_bytes": 1}, "ck_files_included_or_skipped"),
        ({"content_hash": DIGEST}, "ck_files_included_or_skipped"),
        ({"line_count": 1}, "ck_files_included_or_skipped"),
    ],
)
def test_invalid_skipped_file_is_rejected(
    change: dict[str, Any], constraint: str, connection: Connection, commit_id: int
) -> None:
    values = SKIPPED | {"commit_id": commit_id} | change
    assert_rejected(connection, File, values, constraint)


@pytest.mark.parametrize("column", ["commit_id", "path", "path_hash"])
def test_file_identity_is_required(column: str, connection: Connection, commit_id: int) -> None:
    values = INCLUDED | {"commit_id": commit_id, column: None}

    with pytest.raises(IntegrityError, match="null value") as error, connection.begin_nested():
        connection.execute(insert(File).values(values))

    assert diagnostics(error.value).column_name == column


def test_file_needs_an_existing_commit(connection: Connection) -> None:
    values = INCLUDED | {"commit_id": 0}
    assert_rejected(connection, File, values, "fk_files_commit_id_commits")


def test_deleting_a_repository_deletes_its_commits_and_files(
    connection: Connection, commit_id: int
) -> None:
    connection.execute(insert(File).values(commit_id=commit_id, **INCLUDED))

    connection.execute(delete(Repository))

    for model in (Commit, File):
        assert connection.execute(select(func.count()).select_from(model)).scalar_one() == 0


RANGE = {"start_byte": 0, "end_byte": 7, "start_line": 1, "end_line": 1}
SIGNATURE = {f"signature_{name}": value for name, value in RANGE.items()}
DOCSTRING = {f"docstring_{name}": value for name, value in RANGE.items()}
INDEX: dict[str, Any] = {"chunker_version": 2, "target_tokens": 384}
DEFINITION: dict[str, Any] = (
    {"position": 0, "kind": "function", "is_async": False, "name": "f", "qualified_name": "f"}
    | {"occurrence": 1}
    | RANGE
    | SIGNATURE
)
CHUNK: dict[str, Any] = {
    "position": 0,
    "kind": "function",
    "qualified_name": "f",
    "occurrence": 1,
    "part": 1,
    "header_path": "main.py",
    "header_symbol": "f",
    "token_count": 9,
    "identity": DIGEST,
    "content_hash": DIGEST,
    "embedding_input_hash": DIGEST,
}
ROWS: dict[type[Base], dict[str, Any]] = {
    FileDiagnostic: {"position": 0, "code": "syntax_error"} | RANGE,
    FileDefinition: DEFINITION,
    DefinitionDecorator: {"definition_position": 0, "position": 0} | RANGE,
    FileImport: {"position": 0, "module": "os", "level": 0} | RANGE,
    FileModuleName: {"position": 0, "name": "x", "kind": "assignment", "conditional": False}
    | RANGE,
    FileChunk: CHUNK,
    ChunkSpan: {"chunk_position": 0, "position": 0} | RANGE,
    ChunkDefinition: {"chunk_position": 0, "position": 0, "definition_position": 0},
}


@pytest.fixture
def file_id(connection: Connection, commit_id: int) -> int:
    """A file in an index, with one row in every table below it."""
    repository_id = connection.execute(select(Commit.repository_id)).scalar_one()
    statement = insert(File).values(commit_id=commit_id, **INCLUDED).returning(File.id)
    file_id = connection.execute(statement).scalar_one()
    index = INDEX | {"repository_id": repository_id, "commit_id": commit_id}
    connection.execute(insert(RepositoryIndex).values(index))
    connection.execute(
        insert(IndexedFile).values(
            file_id=file_id,
            commit_id=commit_id,
            parse_outcome="partial",
            diagnostic_count=1,
            has_statement_starts=True,
        )
    )
    for table, values in ROWS.items():
        connection.execute(insert(table).values(file_id=file_id, **values))
    return file_id


def count(connection: Connection, table: type[Base]) -> int:
    return connection.execute(select(func.count()).select_from(table)).scalar_one()


@pytest.mark.parametrize("deleted", [RepositoryIndex, IndexedFile, File, Commit])
def test_deleting_an_index_deletes_everything_below_it(
    deleted: type[Base], connection: Connection, file_id: int
) -> None:
    connection.execute(delete(deleted))

    below: list[type[Base]] = [IndexedFile, *ROWS]
    assert {count(connection, table) for table in below} == {0}
    # An index is not the owner of the files and commits.
    assert count(connection, File) == (0 if deleted in (File, Commit) else 1)


def test_repository_has_at_most_one_index(connection: Connection, file_id: int) -> None:
    repository_id = connection.execute(select(Repository.id)).scalar_one()
    other = add_commit(connection, repository_id, "b" * 40)
    values = INDEX | {"repository_id": repository_id, "commit_id": other}

    assert_rejected(connection, RepositoryIndex, values, "pk_repository_indexes")


def test_index_cannot_name_a_commit_of_another_repository(
    connection: Connection, commit_id: int
) -> None:
    other = add_repository(connection, "https://github.com/owner/other")
    values = INDEX | {"repository_id": other, "commit_id": commit_id}

    constraint = "fk_repository_indexes_repository_id_commits"
    assert_rejected(connection, RepositoryIndex, values, constraint)


def test_only_files_of_the_indexed_commit_can_be_indexed(
    connection: Connection, file_id: int
) -> None:
    repository_id = connection.execute(select(Repository.id)).scalar_one()
    indexed = connection.execute(select(RepositoryIndex.commit_id)).scalar_one()
    other = add_commit(connection, repository_id, "b" * 40)
    statement = insert(File).values(commit_id=other, **INCLUDED).returning(File.id)
    other_file = connection.execute(statement).scalar_one()

    # Its own commit has no index, and the indexed commit does not have this file.
    for commit_id, constraint in (
        (other, "fk_indexed_files_commit_id_repository_indexes"),
        (indexed, "fk_indexed_files_commit_id_files"),
    ):
        values = {"file_id": other_file, "commit_id": commit_id}
        assert_rejected(connection, IndexedFile, values, constraint)


@pytest.mark.parametrize(
    ("outcome", "problems", "accepted"),
    [
        (None, None, True),
        ("complete", 0, True),
        ("partial", 1, True),
        ("partial", 100_000, True),
        ("failed", 1, True),
        (None, 0, False),
        ("complete", None, False),
        ("complete", 1, False),
        ("partial", 0, False),
        ("partial", -1, False),
        ("failed", 0, False),
        ("failed", 2, False),
    ],
)
def test_outcome_must_match_its_diagnostics(
    outcome: str | None,
    problems: int | None,
    accepted: bool,
    connection: Connection,
    file_id: int,
) -> None:
    commit_id = connection.execute(select(RepositoryIndex.commit_id)).scalar_one()
    connection.execute(delete(IndexedFile))
    values = {
        "file_id": file_id,
        "commit_id": commit_id,
        "parse_outcome": outcome,
        "diagnostic_count": problems,
        "has_statement_starts": None if outcome is None else outcome != "failed",
    }

    if accepted:
        connection.execute(insert(IndexedFile).values(values))
    else:
        constraint = "ck_indexed_files_outcome_matches_diagnostics"
        assert_rejected(connection, IndexedFile, values, constraint)


@pytest.mark.parametrize(
    ("outcome", "has_starts", "accepted"),
    [
        (None, None, True),
        ("complete", True, True),
        ("complete", False, True),
        ("failed", False, True),
        (None, False, False),
        ("complete", None, False),
        ("failed", True, False),
        ("failed", None, False),
    ],
)
def test_statement_starts_must_match_the_outcome(
    outcome: str | None,
    has_starts: bool | None,
    accepted: bool,
    connection: Connection,
    file_id: int,
) -> None:
    values = {
        "parse_outcome": outcome,
        "diagnostic_count": {None: None, "complete": 0, "failed": 1}[outcome],
        "has_statement_starts": has_starts,
    }
    if accepted:
        connection.execute(update(IndexedFile).values(values))
        return
    with pytest.raises(IntegrityError) as error, connection.begin_nested():
        connection.execute(update(IndexedFile).values(values))
    constraint = "ck_indexed_files_outcome_matches_statement_starts"
    assert diagnostics(error.value).constraint_name == constraint


@pytest.mark.parametrize(
    ("table", "changes"),
    [
        (FileDiagnostic, [{"code": code.value} for code in DiagnosticCode]),
        (FileDiagnostic, [dict.fromkeys(RANGE)]),
        (FileDefinition, [{"kind": kind.value} for kind in DefinitionKind]),
        (FileDefinition, [DOCSTRING, {"parent_position": 0}]),
        (FileModuleName, [{"kind": kind.value} for kind in ModuleNameKind]),
        (
            FileChunk,
            [
                {"kind": kind.value}
                | ({"qualified_name": ""} if kind in (ChunkKind.MODULE, ChunkKind.TEXT) else {})
                for kind in ChunkKind
            ],
        ),
        (FileChunk, [{"part": 2, "split_place": place.value} for place in SplitPlace]),
        (FileChunk, [{"header_symbol": ""}]),
    ],
)
def test_valid_rows_are_accepted(
    table: type[Base], changes: list[dict[str, Any]], connection: Connection, file_id: int
) -> None:
    for position, change in enumerate(changes, start=1):
        values = ROWS[table] | {"file_id": file_id, "position": position} | change
        if table is FileChunk:
            values["identity"] = hashlib.sha256(b"%d" % position).digest()
        connection.execute(insert(table).values(values))


INVALID: list[tuple[type[Base], dict[str, Any], str]] = [
    (RepositoryIndex, {"chunker_version": 0}, "ck_repository_indexes_chunker_version_positive"),
    (RepositoryIndex, {"target_tokens": 0}, "ck_repository_indexes_target_tokens_positive"),
    (IndexedFile, {"parse_outcome": "other"}, "ck_indexed_files_known_parse_outcome"),
    (FileDiagnostic, {"code": "other"}, "ck_diagnostics_known_code"),
    (FileDiagnostic, {"end_line": None}, "ck_diagnostics_complete_range"),
    (FileDefinition, {"kind": "other"}, "ck_definitions_known_kind"),
    (FileDefinition, {"name": ""}, "ck_definitions_name_not_empty"),
    (FileDefinition, {"qualified_name": ""}, "ck_definitions_qualified_name_not_empty"),
    (FileDefinition, {"occurrence": 0}, "ck_definitions_occurrence_positive"),
    (FileDefinition, {"parent_position": 1}, "ck_definitions_parent_before_child"),
    (FileDefinition, {"docstring_end_line": 1}, "ck_definitions_complete_docstring"),
    (FileDefinition, {"signature_end_byte": -1}, "ck_definitions_signature_bytes"),
    (FileDefinition, {"signature_start_line": 2}, "ck_definitions_signature_lines"),
    (FileDefinition, DOCSTRING | {"docstring_start_byte": 8}, "ck_definitions_docstring_bytes"),
    (FileDefinition, DOCSTRING | {"docstring_start_line": 0}, "ck_definitions_docstring_lines"),
    (
        DefinitionDecorator,
        {"definition_position": 9},
        "fk_definition_decorators_file_id_definitions",
    ),
    (FileImport, {"level": -1}, "ck_imports_level_not_negative"),
    (FileImport, {"parent_position": 9}, "fk_imports_file_id_definitions"),
    (FileModuleName, {"name": ""}, "ck_module_names_name_not_empty"),
    (FileModuleName, {"kind": "other"}, "ck_module_names_known_kind"),
    (FileChunk, {"kind": "other"}, "ck_chunks_known_kind"),
    (FileChunk, {"qualified_name": ""}, "ck_chunks_name_matches_kind"),
    (FileChunk, {"kind": "text"}, "ck_chunks_name_matches_kind"),
    (FileChunk, {"occurrence": 0}, "ck_chunks_occurrence_positive"),
    (FileChunk, {"part": 0, "split_place": "line"}, "ck_chunks_part_positive"),
    (FileChunk, {"part": 2}, "ck_chunks_split_place_matches_part"),
    (FileChunk, {"split_place": "line"}, "ck_chunks_split_place_matches_part"),
    (FileChunk, {"part": 2, "split_place": "other"}, "ck_chunks_known_split_place"),
    (FileChunk, {"header_path": ""}, "ck_chunks_header_path_not_empty"),
    (FileChunk, {"token_count": 0}, "ck_chunks_token_count_positive"),
    (FileChunk, {"identity": DIGEST[:31]}, "ck_chunks_identity_length"),
    (FileChunk, {"content_hash": DIGEST[:31]}, "ck_chunks_content_hash_length"),
    (FileChunk, {"embedding_input_hash": b""}, "ck_chunks_embedding_input_hash_length"),
    (FileChunk, {}, "uq_chunks_identity_file_id"),
    (ChunkSpan, {"chunk_position": 9}, "fk_chunk_spans_file_id_chunks"),
    (ChunkDefinition, {"chunk_position": 9}, "fk_chunk_definitions_file_id_chunks"),
    (ChunkDefinition, {"definition_position": 9}, "fk_chunk_definitions_file_id_definitions"),
    (ChunkDefinition, {}, "uq_chunk_definitions_definition_position_file_id_chunk_position"),
    *(
        (table, change, f"ck_{table.__tablename__}_range_{unit}")
        for table in ROWS
        if "start_byte" in ROWS[table]
        for change, unit in (
            ({"start_byte": -1}, "bytes"),
            ({"start_byte": 8}, "bytes"),
            ({"start_line": 0}, "lines"),
            ({"start_line": 2}, "lines"),
        )
    ),
    *(
        (table, {"position": -1}, f"ck_{table.__tablename__}_position_not_negative")
        for table in ROWS
    ),
]


@pytest.mark.parametrize(("table", "change", "constraint"), INVALID)
def test_invalid_row_of_an_index_is_rejected(
    table: type[Base],
    change: dict[str, Any],
    constraint: str,
    connection: Connection,
    file_id: int,
) -> None:
    if table in ROWS:
        values = ROWS[table] | {"file_id": file_id, "position": 1} | change
        if table is FileChunk and change and "identity" not in change:
            values["identity"] = hashlib.sha256(b"other").digest()
        assert_rejected(connection, table, values, constraint)
        return
    with pytest.raises(IntegrityError) as error, connection.begin_nested():
        connection.execute(update(table).values(change))
    assert diagnostics(error.value).constraint_name == constraint


@pytest.mark.parametrize("table", [FileDefinition, FileChunk])
def test_rows_that_others_refer_to_are_found_by_only_one_index(
    table: type[Base], migrated: Engine
) -> None:
    """Another index that starts with the file made storing a file with 10,000 chunks quadratic."""
    name = table.__tablename__
    inspector = inspect(migrated)
    indexes = [index["column_names"] for index in inspector.get_indexes(name)]

    assert inspector.get_pk_constraint(name)["constrained_columns"] == ["file_id", "position"]
    assert indexes
    assert [columns for columns in indexes if columns[0] == "file_id"] == []


def test_upgrade_and_downgrade_keep_the_files(new_database: Callable[[], Engine]) -> None:
    """A database from before the index keeps its files, and no repository counts as indexed."""
    engine = new_database()
    migrate(engine, command.upgrade, "0001")
    with engine.begin() as connection:
        commit_id = add_commit(connection, add_repository(connection))
        connection.execute(insert(File).values(commit_id=commit_id, **INCLUDED))
        before = connection.execute(select(File.__table__)).all()
    old = schema(engine)

    migrate(engine, command.upgrade, "0002")
    with engine.connect() as connection:
        assert connection.execute(select(File.__table__)).all() == before
        assert count(connection, RepositoryIndex) == 0

    migrate(engine, command.downgrade, "0001")
    assert schema(engine) == old
    with engine.connect() as connection:
        assert connection.execute(select(File.__table__)).all() == before
