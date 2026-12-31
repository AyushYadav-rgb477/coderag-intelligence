# ADR 0010: Atomic ingestion and recovery

- **Status:** Accepted. Point 7 is superseded by [ADR 0011](0011-stable-file-ids.md)
- **Date:** 2026-12-31

## Context

One ingestion changes two places: the repository folder and PostgreSQL. No transaction covers both.
A failure must not leave partial data, and two processes must not change one repository together.

The answer to a commit can also be lost. If the connection breaks during the commit, PostgreSQL may
have stored everything or nothing, and the error looks the same.

## Decision

1. **Locks:** take two locks before recovery and fetching, always in this order, and release them in
   reverse order. If one is held already, the ingestion is rejected at once.
   - **File lock:** an operating system lock on `<hash>.lock`, where the hash is made from the
     normalized URL. It protects the folders. It is held until they are final, also while a new
     database connection is opened. It uses `msvcrt` on Windows and `flock` on Linux.
   - **Advisory lock:** a PostgreSQL lock for the same URL. It protects the rows, also from an
     ingestion with another data folder. It belongs to the connection that makes the changes, so it
     can end while folders are being moved. That is why it is not enough alone.

   Both end with the process, so a crash leaves no lock behind. The lock file is empty and stays
   forever. If it were deleted, two processes could each lock a different file with the same name.
2. **Order:** fetch into a temporary folder, store all metadata in one transaction, move the new
   folder into place, commit, then delete the old folder.
3. **Pending file:** before the folders change, write `<hash>.pending.json`. It names this attempt
   and its database transaction, including the PostgreSQL installation and database. Delete it last.
   Until the result is known, the old repository is kept as `<hash>.previous.git`.
4. **Failed commit:** never trust the error. Close the connection, take the advisory lock on a new
   one, and ask PostgreSQL with `pg_xact_status` whether the transaction was committed.
   - Committed: report success and delete the old folder.
   - Rolled back: bring the old folder back and report the error.
   - Not known: change nothing, keep both folders and report an unknown result.
5. **Recovery:** every ingestion first settles a pending file of its repository, by asking for the
   result of the transaction in that file. If it was rolled back, the old folder comes back. If the
   result cannot be determined, nothing changes and the ingestion stops with an error. Outside this
   step, an ingestion only settles its own attempt.
6. **Cleanup:** if the old folder cannot be deleted after a commit, the ingestion is still a success.
   The next ingestion deletes it.
7. **Repeated ingestion:** keep the rows of the repository and the commit, delete the commit's files
   and insert them again, in the same transaction.

Metadata is inserted in batches of at most 1,000 rows. A batch also holds at most as many bytes of
path text as the file size limit, because one path may be that long. There is one exception: a path
that is not UTF-8 is stored as escaped text, which can be four times longer than its bytes. If such a
text is above the limit, it gets a batch of its own.

## Alternatives

- **Only the advisory lock:** if the database session ends while folders are being moved, a second
  ingestion can start. In a test, the active repository then disappeared.
- **Only the file lock:** two data folders could be used with one database at the same time.
- **A lock that is the existence of a file:** it stays behind after a crash.
- **One folder for each version, with the active one named in the database:** nothing needs to be
  moved, but it needs a schema change and a cleanup of old versions. Consider it before M8.
- **Commit first, then move the folder:** a failed move would leave metadata without its files.
- **Check whether the database has the commit:** simpler, but wrong for a commit that was stored
  before. Its older metadata would make a failed attempt look successful.
- **Undo the folder change after every commit error:** loses the new files when the commit worked
  and only its answer was lost.
- **Skip a commit that is already stored:** faster, but changed filter settings would have no effect.
- **Update files in place (upsert):** keeps the file IDs, but it needs an extra step that removes old
  files. Nothing refers to file IDs yet.

## Consequences

- **File IDs change** when a commit is ingested again. [ADR 0011](0011-stable-file-ids.md) replaced
  this before M2 lets other tables refer to files.
- **The data folder must be on a local disk.** On network drives, file locks can be missing or work
  only on one machine, depending on the server and its settings. The application cannot detect this
  reliably. An error is shown only if the disk rejects the lock.
- For the same reason, two machines must not share one data folder.
- Two databases must not share one data folder. The file lock keeps their ingestions apart, but the
  folder would match only the database that was used last.
- One small empty lock file stays for every repository that was ever ingested.
- PostgreSQL forgets the results of very old transactions, and a restored backup is another
  installation. The result of an old pending file can then not be determined, and the owner follows
  the manual steps in the README.
- The pending file is written to the disk at once, but folder moves are not. Recovery is designed for
  a crashed process. A power failure can still damage the folder; ingesting again replaces it.
