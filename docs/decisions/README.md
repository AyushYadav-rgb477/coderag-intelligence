# Architecture Decision Records

Each record explains one important decision: the situation, the choice, the alternatives and the
consequences.

| ADR | Decision |
|---|---|
| [0001](0001-core-technology-stack.md) | Core technology stack |
| [0002](0002-storage-responsibilities.md) | Separate storage responsibilities |
| [0003](0003-networkx-for-dependency-graph.md) | NetworkX for the dependency graph |
| [0004](0004-deployment-strategy.md) | Docker Compose deployment first |
| [0005](0005-llm-provider-interface.md) | Provider-independent LLM interface |
| [0006](0006-response-caching.md) | Response caching |
| [0007](0007-chunking-and-identity.md) | Chunking and stable chunk identity |
| [0008](0008-deterministic-source-extraction.md) | Deterministic source extraction |
| [0009](0009-database-access-and-migrations.md) | Database access and migrations |
| [0010](0010-atomic-ingestion-and-recovery.md) | Atomic ingestion and recovery |
| [0011](0011-stable-file-ids.md) | Stable file IDs |
| [0012](0012-isolated-source-parser.md) | Isolated source parser |
| [0013](0013-symbols-and-imports.md) | Symbols and imports of Python files |
| [0014](0014-chunk-spans-and-hashes.md) | Chunk spans and hashes |
| [0015](0015-token-limit-and-splitting.md) | Token limit and splitting of chunks |
| [0016](0016-checking-parser-answers.md) | Checking the answers of the parser process |
| [0017](0017-parser-memory-limit.md) | Memory limit of the parser process |
| [0018](0018-storing-symbols-and-chunks.md) | Storing symbols and chunks |
| [0019](0019-loading-the-embedding-model.md) | Loading the embedding model |
| [0020](0020-embedding-in-batches.md) | Embedding in batches |
| [0021](0021-publishing-vectors.md) | Publishing vectors with the index. Only proposed |
| [0022](0022-vector-collection.md) | The Qdrant server and the vector collection |

## Process

1. Add a record when a decision is hard to reverse, affects several modules or changes a
   technology. Use the next free number.
2. Use these headings: Context, Decision, Alternatives, Consequences.
3. The owner accepts a record by approving the pull request that adds it. The status **Accepted**
   on `main` means that this has happened. **Proposed** means that it is still open.
4. Do not rewrite an accepted decision. Add a new record and change the old status to
   **Superseded by** with a link. Corrections that keep the meaning are fine.
