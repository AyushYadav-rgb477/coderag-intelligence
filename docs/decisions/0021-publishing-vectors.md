# ADR 0021: Publishing vectors with the index

- **Status:** Proposed. Issue 48 decides it. Nothing in this record is implemented or approved yet
- **Date:** 2027-01-02

## Context

[ADR 0020](0020-embedding-in-batches.md) measured that embedding FastAPI takes 55 minutes, far longer than the 600
seconds of `CODERAG_INDEX_TIMEOUT_SECONDS`. Today everything after the fetch happens in one database
transaction ([ADR 0018](0018-storing-symbols-and-chunks.md)). If embedding became a step of it:

- the transaction would stay open for most of an hour. PostgreSQL could not clean up old rows of any table
  in that time, and a broken connection would undo everything
- the time limit would have to be so long that it no longer protects the steps that exist now

Qdrant takes no part in a PostgreSQL transaction, so no order of steps changes both at once. ADR 0002 already
says that PostgreSQL alone decides which version is active.

## Proposal

### Stages

An ingestion creates a **build** with a new random ID. It becomes visible in the last step only.

| Stage | What happens | Time limit | Transaction |
|---|---|---|---|
| 1. Fetch | As today, into the staging folder | `CODERAG_FETCH_TIMEOUT_SECONDS` | None |
| 2. Embed | Read, parse and chunk the files. Embed each window and write its vectors to Qdrant under the build ID | One of its own. **The owner must approve its value** | None |
| 3. Store and check | Read, parse and chunk again, and store the rows as today. Compare the vectors in Qdrant with the chunks | `CODERAG_INDEX_TIMEOUT_SECONDS`, 600 as today | One |
| 4. Publish | In the same transaction, write the build ID and the embedding configuration to the index of the repository. Move the folders and commit | The same | The same |
| 5. Clean up | Delete the vectors of the build that was replaced | After the result is known | None |

Both locks of ADR 0010 are held from before the fetch until the end, as today. The advisory lock belongs to
the database session and not to a transaction, so it does not need an open transaction in stage 2.

Chunking twice is deliberate. It gives the same chunks for the same commit and settings, and it took about
one minute for FastAPI. In return, no unpublished rows exist in PostgreSQL, and the tables and the
transaction of ADR 0018 stay as they are.

### What is checked before the commit

1. Every chunk has one vector, under an ID that is calculated from the build ID and the chunk's identity.
2. The set of IDs in Qdrant for this build is exactly the set of chunks. Missing and unexpected IDs are errors,
   and comparing the numbers is not enough. Both sides can be read in sorted order, so neither must fit
   into memory.
3. Each vector was made from the text of its chunk. Its `embedding_input_hash` is stored next to it and
   compared.
4. The model, its revision, the dimensions, and the versions of the packages that can change vectors are the
   ones of this build.

### Failures

| Failure | Result |
|---|---|
| Fetching, embedding or Qdrant fails, or the time for embedding ends | Nothing was published. The old index stays active and complete |
| The check, PostgreSQL or the 600 seconds fail | The transaction is undone. The old index stays active |
| The process crashes | The same. The vectors of the build are left over |
| The result of the commit is unknown | The vectors of both builds stay until ADR 0010 settles it |
| The cleanup fails | The new index is published, and the ingestion is a success. The next one cleans up |

Left-over vectors are those of the repository whose build ID is neither active nor part of an unsettled commit.
The next ingestion of the repository deletes them while it holds both locks, so it cannot meet a build that is
still running. A search asks PostgreSQL for the active build first and uses only its vectors.

## Alternatives

- **Everything in one transaction with a longer limit:** the smallest change, with the problems above.
- **Store the rows of both builds in PostgreSQL:** chunking happens once, and an interrupted embedding could
  continue. But every table of the index needs the build in its keys, unpublished rows need a cleanup, and
  both commits need their Git folder, because the source is read from there. Consider it with M8, which also
  needs two commits.
- **Publish the rows first and add vectors later:** the keyword search would work early, but a search by
  meaning would give incomplete results without saying so.
- **A new collection for each build:** is easy to delete, but needs memory and files for every repository.

## Consequences

- An interrupted embedding starts from the beginning. For a large repository this can lose most of an hour.
- The old and the new vectors exist together for a while, so Qdrant needs space for both.
- While a repository is embedded, its old index can be searched, but another ingestion of it is rejected.

## Open decisions for issue 48

- The time limit for embedding. It should follow from the repository limits and the measured speed.
- Whether a failed embedding should be able to continue.
- Which package versions belong to the embedding configuration.
- Who owns the source text, because ADR 0002 and ADR 0018 disagree.

SVG files were 31% of the tokens of FastAPI. Leaving them out changes what can be found, so it is a separate
decision and not part of this proposal.
