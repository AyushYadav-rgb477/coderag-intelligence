# ADR 0010: Atomic ingestion and recovery

- **Status:** Accepted
- **Date:** 2026-12-31

## Context

One ingestion changes two places: the repository folder and PostgreSQL. No transaction covers both.
A failure must not leave partial data, and two processes must not change one repository together.

The answer to a commit can also be lost. If the connection breaks during the commit, PostgreSQL may
have stored everything or nothing, and the error looks the same.

## Decision

1. **Lock:** take a PostgreSQL advisory lock for the normalized URL before fetching, and hold it
   until the folders are final. A second ingestion of the repository is rejected at once. The lock
   belongs to the connection that makes the changes, so a crash releases it and undoes the changes.
2. **Order:** fetch into a temporary folder, store all metadata in one transaction, move the new
   folder into place, commit, then delete the old folder.
3. **Pending file:** before the folders change, write `<hash>.pending.json` with the commit. Delete
   it last. While it exists, the old repository is still there as `<hash>.previous.git`.
4. **Failed commit:** never trust the error. Close the connection, take the lock on a new one, and
   ask PostgreSQL with `pg_xact_status` whether the transaction was committed.
   - Committed: report success and delete the old folder.
   - Rolled back: bring the old folder back and report the error.
   - Not known: change nothing, keep both folders and report an unknown result.
5. **Recovery:** every ingestion first settles a pending file of its repository. The new folder
   stays only if the database has its commit. Otherwise the old folder comes back.
6. **Cleanup:** if the old folder cannot be deleted after a commit, the ingestion is still a success.
   The next ingestion deletes it.
7. **Repeated ingestion:** keep the rows of the repository and the commit, delete the commit's files
   and insert them again, in the same transaction.

Metadata is inserted in batches of at most 1,000 rows. A batch also holds at most as many bytes of
path text as the file size limit, because one path may be that long.

## Alternatives

- **Lock file:** works without a database, but it stays behind after a crash.
- **Commit first, then move the folder:** a failed move would leave metadata without its files.
- **Undo the folder change after every commit error:** loses the new files when the commit worked
  and only its answer was lost.
- **Skip a commit that is already stored:** faster, but changed filter settings would have no effect.
- **Update files in place (upsert):** keeps the file IDs, but it needs an extra step that removes old
  files. Nothing refers to file IDs yet.

## Consequences

- **File IDs change** when a commit is ingested again. Before M2 lets other tables refer to files,
  evaluate upserts on `(commit_id, path_hash)`, which would keep the IDs.
- Advisory locks belong to one database. Two databases must not share one data folder.
- If a commit that was stored before is ingested again and the process stops before the new commit
  is stored, the older metadata of the same commit stays. The folder still matches it.
- The pending file is written to the disk at once, but folder moves are not. Recovery is designed for
  a crashed process. A power failure can still damage the folder; ingesting again replaces it.
