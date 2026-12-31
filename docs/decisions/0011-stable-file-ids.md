# ADR 0011: Stable file IDs

- **Status:** Accepted
- **Date:** 2026-12-31

This replaces point 7 of the decision in
[ADR 0010](0010-atomic-ingestion-and-recovery.md), which deleted and inserted the files of a commit
again. The rest of ADR 0010 still applies.

## Context

M2 adds tables for symbols and chunks that refer to files by ID. With deleting and inserting, every
repeated ingestion gave all files new IDs. It would have removed or broken everything that refers to
them.

## Decision

A repeated ingestion of a commit changes its rows in place, in the same transaction as before:

1. Record the path hash of every listed file in a temporary table, which ends with the transaction.
   A repeated path is an error.
2. Insert each file, or update the row that has the same `commit_id` and `path_hash`. All other
   columns are replaced together, so a file can change between included and skipped and keep its ID.
   Rows without a change are not written.
3. Delete the commit's rows whose path hash was not recorded.

The limits for batches in ADR 0010 stay the same. The database schema does not change.

### Two identities

| Identity | Built from | Valid for |
|---|---|---|
| File ID | Number from the database, for one `commit_id` and `path_hash` | One file of one commit, in one database |
| Chunk identity ([ADR 0007](0007-chunking-and-identity.md)) | Repository, path, symbol and more | The same chunk across commits |

The same path in another commit has another file ID. Never use a file ID to follow code across
commits, and never make it part of a chunk identity or a hash.

## Alternatives

- **Keep all path hashes in memory:** needs no temporary table, but memory grows with the number of
  files. A repeated path in a later batch would silently replace the first one.
- **A column with the last ingestion:** needs a migration and writes every row each time.
- **Calculate the ID from the commit and the path:** stable without a lookup, but it needs a schema
  change and larger keys in every table that refers to files.

## Consequences

- Tables can refer to `files.id` with a foreign key. If a file stays but its content or status
  changes, the ingestion must update its symbols and chunks itself.
- PostgreSQL uses up ID numbers even when a row exists already, so the IDs have gaps.
- Storing takes longer. For 55,000 files, the most that the default limits allow, it took 9 to 11
  seconds instead of 6 to 7 on the owner's machine.
- The database user needs the right to create temporary tables. PostgreSQL gives it by default.
