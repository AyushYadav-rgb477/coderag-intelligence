# ADR 0002: Separate storage responsibilities

- **Status:** Accepted
- **Date:** 2026-12-28

## Context

The system uses PostgreSQL, Qdrant, a BM25 index, a NetworkX graph and the filesystem. Without
clear ownership, the same fact can exist in several places and disagree.

## Decision

| Storage | Owns | Does not hold |
|---|---|---|
| PostgreSQL | Repositories, commits, files, chunk text and locations, index versions, jobs and cached responses | Vectors |
| Qdrant | Vectors, chunk IDs and filter fields | Source text or line numbers |
| BM25 files | Keyword statistics for one index version | Metadata |
| Graph snapshots | Nodes and edges for one index version | Source text |
| Filesystem | Bare clones, model files, and the BM25 and graph files | The active version |

1. PostgreSQL is the only authority for which index version is active.
2. Qdrant, BM25 and graph data are derived. They can always be rebuilt from PostgreSQL and the
   Git repository.
3. Publishing a version is one PostgreSQL transaction, made after the other stores are written
   and checked.
4. Search results contain chunk IDs. Text and line numbers are then loaded from PostgreSQL, with
   the repository scope checked again.
5. Saved files use data formats such as JSON or the library's own array format. Python's pickle
   format is not used, because loading a tampered pickle file can run code.

Jobs start as a PostgreSQL table that the worker reads. M11 completes this design.

## Alternatives

- **Store source text in Qdrant as well:** saves one lookup, but creates a second copy that can
  become outdated.
- **Store everything in PostgreSQL:** simpler to operate, but replaces the approved vector and
  graph tools.
- **Redis with a job queue library:** a common choice, but another service that one worker does
  not need.

## Consequences

- There is no transaction across all stores. Ordered writes, consistency checks and cleanup of
  unpublished data are required.
- Every answer needs an extra PostgreSQL lookup, which is small compared with an LLM call.
- Losing Qdrant or the index files costs time, but no information.
