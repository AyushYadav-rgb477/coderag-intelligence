# Requirements

Traceable requirements for CodeRAG Intelligence, derived from
[PROJECT_CONTEXT.md](PROJECT_CONTEXT.md). [ROADMAP.md](ROADMAP.md) lists the tasks that
deliver them.

- IDs are permanent. Do not renumber or reuse them.
- **Milestone** is where a requirement is first delivered. Later milestones may extend it.
- Changing or removing a requirement needs the owner's approval.

## Functional requirements

### Repository ingestion

| ID | Requirement | Milestone |
|---|---|---|
| FR-ING-01 | Accept a public GitHub repository URL and reject invalid or unsupported URLs with a clear error. | M1 |
| FR-ING-02 | Clone each repository into its own directory under a configurable storage location. | M1 |
| FR-ING-03 | Support optional branch or commit selection, and record the resolved commit SHA. | M1 |
| FR-ING-04 | Exclude binary, generated, vendored and configured files, and record why each was skipped. | M1 |
| FR-ING-05 | Detect the programming language of each included file. | M1 |
| FR-ING-06 | Store repository, commit and file metadata in PostgreSQL, using database migrations. | M1 |
| FR-ING-07 | Extract source deterministically: the same commit always gives the same content hashes on every platform. | M1 |

### Parsing and chunking

| ID | Requirement | Milestone |
|---|---|---|
| FR-PAR-01 | Parse Python with Tree-sitter, and keep usable results from files that contain syntax errors. | M2 |
| FR-PAR-02 | Extract functions, methods and classes. | M2 |
| FR-PAR-03 | Extract imports and symbols. | M2 |
| FR-PAR-04 | Record the file path and exact start and end lines of every extracted item. | M2 |
| FR-PAR-05 | Support JavaScript, TypeScript, Java and C++, each with its own parser and tests. | M9 |
| FR-PAR-06 | Provide language-specific chunking and symbol resolution behind a common interface. | M9 |
| FR-CHK-01 | Create function-level and class-level chunks along logical code boundaries. | M2 |
| FR-CHK-02 | Keep every embedding input within the model's token limit, including metadata and special tokens. | M2 |
| FR-CHK-03 | Split oversized code with a token-aware fallback that keeps accurate line ranges and symbol information. | M2 |
| FR-CHK-04 | Give each chunk a stable identity, a content hash and a source version. | M2 |
| FR-CHK-05 | Record the chunker version and embedding model version with indexed data. | M3 |

### Indexing and retrieval

| ID | Requirement | Milestone |
|---|---|---|
| FR-IDX-01 | Generate embeddings in batches. | M3 |
| FR-IDX-02 | Store vectors and their metadata in Qdrant. | M3 |
| FR-IDX-03 | Provide dense semantic search. | M3 |
| FR-IDX-04 | Filter search by repository and indexed commit. | M3 |
| FR-RET-01 | Provide BM25 retrieval with identifier-aware tokenization. | M4 |
| FR-RET-02 | Combine dense and sparse results with Reciprocal Rank Fusion. | M4 |
| FR-RET-03 | Rerank results with a cross-encoder that can be turned off. | M4 |
| FR-RET-04 | Make top-k and the retrieval strategy configurable, so each strategy can run independently. | M4 |
| FR-RET-05 | Expand retrieved context using the dependency graph. | M5 |

### Dependency graph

| ID | Requirement | Milestone |
|---|---|---|
| FR-GRA-01 | Represent code entities as typed nodes and relationships as typed edges. | M5 |
| FR-GRA-02 | Build import, call, inheritance and reference relationships. | M5 |
| FR-GRA-03 | Mark each relationship as resolved, unresolved or uncertain. | M5 |
| FR-GRA-04 | Support reverse dependency and multi-hop traversal. | M5 |
| FR-GRA-05 | Report potentially affected functions, files and modules, and describe them as potential. | M5 |

### Answer generation

| ID | Requirement | Milestone |
|---|---|---|
| FR-GEN-01 | Access LLMs through a provider-independent interface with Groq, optional Ollama and mock providers. | M6 |
| FR-GEN-02 | Assemble context within a configured token budget. | M6 |
| FR-GEN-03 | Generate structured answers grounded in retrieved source code. | M6 |
| FR-GEN-04 | Cite repository, commit SHA, file path, line range and snippet, with a commit-specific GitHub link when available. | M6 |
| FR-GEN-05 | State when the retrieved evidence is insufficient. | M6 |
| FR-GEN-06 | Cache responses using keys that include the model, prompt configuration, retrieval configuration and index version. | M6 |

### Adaptive retrieval and verification

| ID | Requirement | Milestone |
|---|---|---|
| FR-ADA-01 | Classify questions and use graph retrieval only when it is relevant. | M7 |
| FR-ADA-02 | Grade the relevance of retrieved context and rewrite the query when it is weak. | M7 |
| FR-ADA-03 | Bound the number of retrieval retries. | M7 |
| FR-ADA-04 | Validate every citation against the indexed source. | M7 |
| FR-ADA-05 | Check that answers are supported by the retrieved evidence. | M7 |
| FR-ADA-06 | Abstain when a reliable answer cannot be given. | M7 |

### Incremental indexing

| ID | Requirement | Milestone |
|---|---|---|
| FR-INC-01 | Detect added, modified and deleted files between two commits. | M8 |
| FR-INC-02 | Update only the affected chunks, vectors and sparse index entries. | M8 |
| FR-INC-03 | Update the affected parts of the dependency graph. | M8 |
| FR-INC-04 | Check consistency before publishing a new index version, and keep the previous version usable if an update fails. | M8 |

### API and user interface

| ID | Requirement | Milestone |
|---|---|---|
| FR-API-01 | Provide a minimal API to index a repository, read its status and ask a question. | M6.5 |
| FR-API-02 | Provide repository, search, question-answering, graph and impact analysis endpoints. | M11 |
| FR-API-03 | Run indexing as background jobs that report progress. | M11 |
| FR-API-04 | Stream generated answers. | M11 |
| FR-API-05 | Return consistent errors and publish OpenAPI documentation. | M11 |
| FR-UI-01 | Provide a basic page to index a repository and chat with cited answers. | M6.5 |
| FR-UI-02 | Provide a repository dashboard with indexing progress. | M12 |
| FR-UI-03 | Provide a syntax-highlighted code viewer opened from clickable citations. | M12 |
| FR-UI-04 | Visualize dependencies and impact analysis interactively. | M12 |
| FR-UI-05 | Provide code search and retrieval settings. | M12 |
| FR-UI-06 | Work on desktop and mobile screen sizes. | M12 |

### Evaluation

| ID | Requirement | Milestone |
|---|---|---|
| FR-EVA-01 | Measure retrieval components on a small development set as they are built. | M4 |
| FR-EVA-02 | Prepare a manually verified benchmark from repositories pinned to commits. | M10 |
| FR-EVA-03 | Compare configurations E0 to E6 under the same settings. | M10 |
| FR-EVA-04 | Measure answer correctness, faithfulness, citation accuracy and abstention accuracy. | M10 |
| FR-EVA-05 | Measure query, indexing and incremental indexing performance. | M10 |
| FR-EVA-06 | Run ablation studies of individual components. | M10 |
| FR-EVA-07 | Publish reproducible results with the exact configuration, provider and model. | M10 |

## Non-functional requirements

| ID | Requirement | Milestone |
|---|---|---|
| NFR-01 | Reproduce environments from lockfiles, with Python 3.12 managed by `uv`. | M0 |
| NFR-02 | Run development, tests and the application on a CPU-only machine. | M0 |
| NFR-03 | Check linting, types and tests automatically on every pull request. | M0 |
| NFR-04 | Run automated tests without API keys, using mock providers. | M0 |
| NFR-05 | Configure the application through environment variables documented in `.env.example`. | M0 |
| NFR-06 | Keep the shared project context sufficient for any assistant or account to continue. | M0 |
| NFR-07 | Keep PostgreSQL, Qdrant, BM25, NetworkX and filesystem responsibilities separate. | M1 |
| NFR-08 | Use structured logging and meaningful errors, and record performance metrics. | M13 |
| NFR-09 | Provide a reproducible Docker Compose deployment. | M13 |
| NFR-10 | Keep monetary cost at zero where feasible, with local deployment and a recorded demo as the fallback. | M13 |
| NFR-11 | Document setup, architecture, API, limitations and results for users and reviewers. | M14 |

## Security requirements

| ID | Requirement | Milestone |
|---|---|---|
| SEC-01 | Never commit or log secrets. | M0 |
| SEC-02 | Allow only validated GitHub HTTPS URLs, so ingestion cannot reach other hosts or local paths. | M1 |
| SEC-03 | Never execute code from ingested repositories, including hooks, submodules and Git filters. | M1 |
| SEC-04 | Prevent path traversal and symlink escapes. | M1 |
| SEC-05 | Enforce repository size, file size, file count and time limits. | M1 |
| SEC-06 | Isolate each repository's data in storage and in retrieval results. | M3 |
| SEC-07 | Treat retrieved content as data that cannot override application instructions. | M6 |
| SEC-08 | Bound timeouts and retries for every external call. | M6 |
| SEC-09 | Validate API input and limit request rates. | M11 |
| SEC-10 | Test the security controls, including hostile repositories. | M13 |

## Proposed repository limits

These starting values are configurable. They become the approved defaults when the owner
approves the pull request that adds them. They are estimates, so M1 and M3 must check them
against measured clone and embedding times on the owner's machine.

| Limit | Proposed default | When exceeded |
|---|---|---|
| Repository size on disk | 200 MB | Reject the repository |
| Clone time | 120 seconds | Stop and clean up |
| Included source files | 5,000 | Reject the repository |
| Skipped files | 50,000 | Reject the repository |
| Total included source | 50 MB | Reject the repository |
| Single file size | 1 MB | Skip the file and record the reason |
| Parsing time for one file | 10 seconds | Report the file as failed |
| Symbols of one file | 10,000 | Report the file as failed |
| Characters of a qualified name | 1,000 | Report the file as failed |
| Response of the parser process for one file | 2 MiB | Report the file as failed |
| Indexing jobs at one time | 1 | Queue the job |
| Retrieval retries per question | 2 | Answer from existing evidence or abstain |

## Outside the current scope

- Private repository authentication.
- Git hosts other than GitHub.
- Executing or dynamically tracing repository code.
- User accounts and multi-tenant access control.
