# ADR 0009: Database access and migrations

- **Status:** Accepted
- **Date:** 2026-12-31

## Context

PostgreSQL holds the metadata ([ADR 0002](0002-storage-responsibilities.md)). The code needs a way
to query it, to change its tables safely, and to test against a real server.

File paths come from untrusted repositories. A path in Git is a sequence of bytes. It may not be
valid text, and it may be longer than PostgreSQL can put in an index.

## Decision

1. Use PostgreSQL 18, SQLAlchemy 2.1 with the synchronous Psycopg 3 driver, and Alembic.
2. Change tables only through migrations. A test builds one database from the migrations and one
   from the models, and compares the columns, constraints and indexes that PostgreSQL stored.
3. Put data rules into database constraints, not only into Python code.
4. Identify a file in a commit by the SHA-256 of the path's original bytes. The readable path is for
   display only. Hashes are stored as 32 bytes.
5. Keep included and skipped files in one table. A constraint allows either complete metadata or
   only a skip reason.
6. Run tests on a separate server that keeps its data in memory. Tests create databases with random
   names and never read the application's database settings. Before a test changes a database, the
   server must confirm its name. A server address with parameters is rejected, because a parameter
   can replace the database name.

## Alternatives

- **Psycopg without SQLAlchemy:** fewer layers, but migrations, table definitions and result types
  would need custom code.
- **Asynchronous access:** useful for many simultaneous connections, but harder to write and test.
  Ingestion is one job at a time, and FastAPI can run synchronous code in threads.
- **SQLite for tests:** needs no server, but it does not support the same constraints and types.
- **Unique index on the path text:** two different paths can have the same escaped text, and long
  paths exceed the index size limit.
- **Separate tables for included and skipped files:** simpler constraints, but nothing would stop
  one path from being in both tables.

## Consequences

- Database tests need Docker locally. Without a configured test server they are skipped, but in CI
  a missing server is a failure.
- A new skip reason needs a migration, because the database accepts only known reasons.
- Alembic does not notice changed check constraints by itself, so the comparison test must stay.
- Psycopg uses the LGPL-3.0 license. It is an unmodified dependency, and the project stays MIT.
