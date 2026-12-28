# ADR 0001: Core technology stack

- **Status:** Accepted
- **Date:** 2026-12-28

## Context

The project needs code parsing, machine learning models, search, an API and a web interface. It
must run on a Windows machine without a GPU, cost nothing where feasible, and be something the
owner can explain in interviews.

## Decision

| Need | Choice | Main reason |
|---|---|---|
| Backend | Python 3.12 and FastAPI | The strongest support for ML and parsing, with typed APIs and generated OpenAPI documentation |
| Parsing | Tree-sitter | One approach for all five languages, and it tolerates syntax errors |
| Embeddings | `BAAI/bge-small-en-v1.5` | Small enough for a CPU, with 384 dimensions and an MIT license |
| Vector search | Qdrant | Filtered vector search, local operation and a clear separation from relational data |
| Keyword search | BM25 | Finds exact identifiers that embeddings can miss |
| Reranking | `cross-encoder/ms-marco-MiniLM-L6-v2` | Small, free and a measurable baseline |
| Orchestration | LangGraph | Explicit state, branches and bounded loops for M7 |
| Metadata | PostgreSQL | Transactions, constraints and migrations |
| Frontend | React, TypeScript and Vite | A widely used, typed setup that works with React Flow |

The models are starting points. They sit behind interfaces and are judged by measurement.

## Alternatives

- **Python's `ast` module:** simpler for Python, but it cannot parse other languages or files
  with syntax errors.
- **pgvector instead of Qdrant:** one database less to run, and a reasonable choice at this scale.
  Qdrant was chosen for its search and filtering features and to keep search separate from
  metadata. The cost is keeping two stores consistent.
- **FAISS:** fast, but filtering, persistence and updates would need custom code.
- **Embedding models trained on code:** possibly better for code, but often larger. They can be
  compared later through the same interface.
- **Plain Python instead of LangGraph:** enough for M6, which therefore does not use LangGraph.
  M7 adds branches and retries, where an explicit graph helps.
- **Next.js:** its server features duplicate FastAPI and are not needed.

## Consequences

- PostgreSQL and Qdrant both have to run during development.
- The first embedding model was not trained mainly on code, so its quality is a risk to measure
  in M3 and M4.
- The project context lists the reranker as `ms-marco-MiniLM-L-6-v2`. That name now redirects to
  `ms-marco-MiniLM-L6-v2`, which is the same model.
