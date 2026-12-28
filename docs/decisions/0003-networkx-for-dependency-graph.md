# ADR 0003: NetworkX for the dependency graph

- **Status:** Accepted
- **Date:** 2026-12-28

## Context

The system needs reverse dependencies, multi-hop traversal and impact analysis within one
repository. The proposed limit is 5,000 source files for each repository.

## Decision

Build a typed directed graph in NetworkX and save one snapshot for each index version. Load it
into memory when it is needed. All graph access goes through the `graph` module.

Several relationships can exist between the same two items, so the graph allows parallel edges.
Every edge records its type, source location and whether it is resolved, unresolved or uncertain.

## Alternatives

- **Neo4j:** strong for very large or shared graphs, with its own query language. It adds a
  service with noticeable memory use and another store to keep consistent.
- **Recursive queries in PostgreSQL:** no extra library, but traversal and graph algorithms are
  harder to write and test.
- **rustworkx or igraph:** faster, but less familiar. They remain options if NetworkX is too slow.

## Consequences

- No additional service is needed, and tests run in memory.
- Memory use grows with the repository. M5 measures it on a repository near the size limit.
- Traversal must have depth and size limits.
- Moving to another graph library or database would affect only the `graph` module.
