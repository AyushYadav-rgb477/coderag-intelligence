# Roadmap

The tasks planned for each milestone. Requirement IDs refer to
[REQUIREMENTS.md](REQUIREMENTS.md).

- This file holds no status. See
  [GitHub Issues](https://github.com/AyushYadav-rgb477/coderag-intelligence/issues) and
  [GitHub Milestones](https://github.com/AyushYadav-rgb477/coderag-intelligence/milestones?state=all).
- Tasks marked **Added** were not in the owner's original list of 131. They come from
  decisions approved later or from requirements that the list did not cover.
- Issues are created when a milestone starts. A task normally becomes one issue. Closely
  related small tasks may share an issue.
- There are no deadlines. Work moves to the next milestone when the current one is complete
  and verified.

## Rules for every milestone

A milestone is complete when all its tasks meet their "Done when" condition and:

- Tests exist for new behavior, including failure cases, and all checks pass.
- Measurements listed for the milestone in [EVALUATION.md](EVALUATION.md) are recorded.
- Affected documentation, `PROGRESS.md` and `HANDOFF.md` are current.
- The owner can explain the main concepts and has reviewed the result.

## Dependencies

| Milestone | Needs | Reason |
|---|---|---|
| M0 | None | Foundation |
| M1 | M0 | Project setup and CI |
| M2 | M1 | Filtered files from a known commit |
| M3 | M2 | Chunks with stable identities |
| M4 | M3 | Dense search to combine with BM25 |
| M5 | M2, M4 | Symbols, and retrieval to expand |
| M6 | M4 | Ranked context. M5 is not strictly required but comes first |
| M6.5 | M6 | A complete question-answering path |
| M7 | M5, M6 | Graph retrieval and basic generation |
| M8 | M3, M4, M5 | All the indexes that must be updated |
| M9 | M2, M5, M8 | Parser, graph and update behavior to extend |
| M10 | M7, M8, M9 | Every configuration and language to evaluate |
| M11 | M6.5, M7, M8 | Extends the first API with the finished engine |
| M12 | M6.5, M11 | Extends the first interface with the full API |
| M13 | M11, M12 | The complete application |
| M14 | M10, M13 | Final results and deployment |

## M0: Project foundation

Establish the development environment and engineering standards.

| ID | Task | Done when | Requirements |
|---|---|---|---|
| M0-T01 | Create public GitHub repository | The repository is public and `main` is protected. | NFR-06 |
| M0-T02 | Initialize LICENSE and .gitignore | The MIT License is present, and secrets and generated files are ignored. | SEC-01 |
| M0-T03 | Create repository structure | Folders exist only where they hold real content. | NFR-06 |
| M0-T04 | Define project requirements | Requirements, roadmap and evaluation plan are approved. | NFR-06 |
| M0-T05 | Document architecture and technology decisions | The architecture document and decision records are approved. | NFR-06 |
| M0-T06 | Configure Python and frontend environments | Both projects install from lockfiles on Windows, run on CPU and document their settings. | NFR-01, NFR-02, NFR-05 |
| M0-T07 | Configure linting and initial CI | Lint, type and test checks run on each pull request without API keys and are required on `main`. | NFR-03, NFR-04 |
| M0-T08 | Create shared AI context files | A new assistant can continue from the repository alone. | NFR-06 |

**Out of scope:** product features.

## M1: Repository ingestion and PostgreSQL metadata

Ingest GitHub repositories safely.

| ID | Task | Done when | Requirements |
|---|---|---|---|
| M1-T01 | GitHub URL validation | Valid public URLs are normalized. Other hosts, schemes, embedded credentials and local paths are rejected. | FR-ING-01, SEC-02 |
| M1-T02 | Repository cloning | A public repository is cloned into an isolated directory with line-ending conversion, hooks, submodules and filters disabled. Failures clean up. | FR-ING-02, FR-ING-07, SEC-03 |
| M1-T03 | Branch and commit selection | A branch, commit or the default branch resolves to a recorded SHA. Unknown references give a clear error. | FR-ING-03 |
| M1-T04 | Language detection | Each included file has a language or is marked unknown. | FR-ING-05 |
| M1-T05 | File filtering and exclusion rules | Excluded files are skipped with a recorded reason, and links cannot lead outside the repository. | FR-ING-04, SEC-04 |
| M1-T06 | Repository metadata extraction | Repository, commit and file metadata, including content hashes, is produced identically on repeated runs. | FR-ING-06, FR-ING-07 |
| M1-T07 | Repository size and resource limits | Every ingestion limit is configurable, enforced and tested. | SEC-05 |
| M1-T08 | Ingestion unit tests | Tests cover valid input, hostile input and failures without needing network access. | FR-ING-01, SEC-02, SEC-04 |
| M1-T09 | **Added:** PostgreSQL schema and migrations | A development database starts through Docker Compose, and migrations create the minimal repository, commit and file tables. | FR-ING-06, NFR-07 |

**Out of scope:** private repositories, parsing and embeddings.

## M2: AST parsing and intelligent code chunking

Convert raw source code into structured, searchable units.

| ID | Task | Done when | Requirements |
|---|---|---|---|
| M2-T01 | Tree-sitter integration | Python source is parsed through a small parser interface with pinned grammar versions. | FR-PAR-01 |
| M2-T02 | Python AST parsing | Valid files parse, and files with syntax errors still return usable parts. | FR-PAR-01 |
| M2-T03 | Function and class extraction | Functions, methods and classes are extracted, including nested, async and decorated ones. | FR-PAR-02 |
| M2-T04 | Import and symbol extraction | Absolute, relative and aliased imports are recorded with module-level symbols. | FR-PAR-03 |
| M2-T05 | Function-level chunking | Each function or method that fits forms one chunk with its decorators and docstring. | FR-CHK-01 |
| M2-T06 | Class-level chunking | A class gets a chunk that describes it without duplicating every method body. | FR-CHK-01 |
| M2-T07 | Token-aware fallback chunking | No embedding input exceeds the model limit, counted with the model's own tokenizer. | FR-CHK-02, FR-CHK-03 |
| M2-T08 | File path and line number metadata | Each chunk's line range reproduces its exact source text. | FR-PAR-04 |
| M2-T09 | Parser and chunking tests | Tests cover empty files, Unicode, syntax errors and oversized functions. | FR-PAR-01, FR-CHK-03 |
| M2-T10 | **Added:** Chunk identity and content hashes | Unchanged code keeps its identity and hash when other parts of the repository change. | FR-CHK-04 |

**Out of scope:** languages other than Python, embeddings and resolving symbols across files.

## M3: Embeddings and vector indexing

Convert code chunks into vector representations.

| ID | Task | Done when | Requirements |
|---|---|---|---|
| M3-T01 | Embedding model integration | The configured model and revision load on CPU behind a replaceable interface. | FR-IDX-01 |
| M3-T02 | Batch embedding generation | Batches give the same vectors as single inputs within tolerance, and throughput is recorded. | FR-IDX-01 |
| M3-T03 | Qdrant configuration | Qdrant runs locally through Docker Compose with settings from the environment. | FR-IDX-02 |
| M3-T04 | Vector collection design | The design covers dimensions, distance, payload indexes and repository isolation. | FR-IDX-02, SEC-06 |
| M3-T05 | Metadata persistence | Vectors link to chunk identity and source, and record chunker and embedding versions. | FR-IDX-02, FR-CHK-05 |
| M3-T06 | Dense similarity search | A question returns ranked chunks with scores and source locations. | FR-IDX-03 |
| M3-T07 | Repository-level filtering | Results never include another repository or an unselected commit. | FR-IDX-04, SEC-06 |
| M3-T08 | Indexing tests | Tests cover repeated indexing, model mismatch and an unavailable database. | FR-IDX-02, FR-CHK-05 |

**Out of scope:** keyword search and automatic incremental updates.

## M4: Hybrid retrieval and reranking

Combine semantic and keyword search.

| ID | Task | Done when | Requirements |
|---|---|---|---|
| M4-T01 | BM25 indexing | An index can be built, saved and loaded for one repository version. | FR-RET-01 |
| M4-T02 | Identifier-aware tokenization | `getUserName`, `get_user_name` and dotted names match both whole names and their parts. | FR-RET-01 |
| M4-T03 | Sparse retrieval | BM25 returns results in the shared result format with repository filtering. | FR-RET-01 |
| M4-T04 | Dense retrieval | The M3 search is available through the same retriever interface. | FR-RET-04 |
| M4-T05 | Reciprocal Rank Fusion | Fused rankings match hand-calculated examples, and ties are deterministic. | FR-RET-02 |
| M4-T06 | Cross-encoder reranking | Reranking can be turned off, and its quality and latency effects are recorded. The target size of chunks is evaluated with the tokenizer of the reranker. | FR-RET-03 |
| M4-T07 | Retrieval configuration | Strategy, top-k values and fusion settings are validated configuration. | FR-RET-04 |
| M4-T08 | Retrieval integration tests | Every strategy runs against a small fixture repository. | FR-RET-02, FR-RET-04 |
| M4-T09 | **Added:** Retrieval development set and metrics | A small development set and tested Recall@K, Precision@K, MRR and nDCG functions compare the strategies. | FR-EVA-01 |

**Out of scope:** graph retrieval, answer generation and the final benchmark.

## M5: Dependency graph and impact analysis

Analyze relationships between code symbols and modules.

| ID | Task | Done when | Requirements |
|---|---|---|---|
| M5-T01 | Graph node and edge schema | Typed nodes and edges include source locations and resolution status. | FR-GRA-01, FR-GRA-03 |
| M5-T02 | Import dependency graph | Internal imports link to files or modules, and external imports are marked. | FR-GRA-02 |
| M5-T03 | Function call graph | Detected calls are recorded, including those that cannot be resolved. | FR-GRA-02, FR-GRA-03 |
| M5-T04 | Symbol resolution | Local, imported, inherited and referenced symbols are resolved where static analysis allows. | FR-GRA-02, FR-GRA-03 |
| M5-T05 | Reverse dependency traversal | Callers and importers of a symbol can be listed. | FR-GRA-04 |
| M5-T06 | Multi-hop graph retrieval | Depth-limited and size-limited expansion adds related chunks to retrieval results. | FR-GRA-04, FR-RET-05 |
| M5-T07 | Potential change impact analysis | Results show the affected items, the path to each and its certainty. | FR-GRA-05 |
| M5-T08 | Graph accuracy tests | Precision and recall are measured against a hand-labelled fixture that includes cycles. | FR-GRA-02, FR-GRA-04 |

**Out of scope:** runtime tracing and graph visualization.

## M6: Basic RAG with source-grounded citations

Generate grounded answers from retrieved code.

| ID | Task | Done when | Requirements |
|---|---|---|---|
| M6-T01 | LLM provider abstraction | Groq, Ollama and mock providers pass the same tests, with bounded timeouts and retries. | FR-GEN-01, SEC-08 |
| M6-T02 | Prompt construction | Versioned prompts separate instructions from untrusted code, tested with injection attempts. | FR-GEN-03, SEC-07 |
| M6-T03 | Context assembly | Context is ordered and free of duplicates, and each part keeps its source. | FR-GEN-02 |
| M6-T04 | Token budget management | Prompt and answer stay within the configured budget for the selected model. | FR-GEN-02 |
| M6-T05 | Structured answer generation | Output is validated against a schema, and malformed output is handled. | FR-GEN-03 |
| M6-T06 | File and line-level citations | Citations come only from the supplied context and contain every required field. | FR-GEN-04 |
| M6-T07 | Commit-specific GitHub source links | Links open the cited lines at the indexed commit. | FR-GEN-04 |
| M6-T08 | Insufficient evidence handling | Empty or weak retrieval gives an explicit response instead of a guess. | FR-GEN-05 |
| M6-T09 | **Added:** Provider verification and model selection | Groq account limits and models are confirmed, small Ollama models are benchmarked, and the choice is recorded in an ADR. | FR-GEN-01 |
| M6-T10 | **Added:** Response caching | A change to the model, prompt, retrieval configuration or index version never returns an old answer. | FR-GEN-06 |

**Out of scope:** query rewriting, semantic verification of answers and the web interface.

## M6.5: End-to-end vertical slice

Connect the engine to a small working application. The owner approved this milestone after
the original list, so every task is **Added**.

| ID | Task | Done when | Requirements |
|---|---|---|---|
| M6.5-T01 | Minimal FastAPI backend | Endpoints index a repository, report status and answer a question. | FR-API-01 |
| M6.5-T02 | Repository indexing interface | A user can submit a URL and see progress, success or a clear error. | FR-UI-01 |
| M6.5-T03 | Basic React chat interface | A user can ask about an indexed repository and see loading and error states. | FR-UI-01 |
| M6.5-T04 | Source-grounded question answering | The API uses the M6 engine without duplicating its logic. | FR-API-01 |
| M6.5-T05 | File and line-level citations | Answers show citations that open the correct GitHub lines. | FR-UI-01 |
| M6.5-T06 | End-to-end integration tests | An automated test indexes a fixture repository and gets a cited answer through the UI, using the mock provider. | FR-API-01, FR-UI-01 |

**Out of scope:** streaming, the code viewer, graph pages and public deployment. M11 and M12
extend this code instead of rebuilding it.

## M7: Adaptive RAG and answer verification

Make retrieval and generation more reliable.

| ID | Task | Done when | Requirements |
|---|---|---|---|
| M7-T01 | LangGraph workflow | The workflow has typed state, and each step can be tested alone. | FR-ADA-01 |
| M7-T02 | Query classification | Question types are assigned, measured on labelled examples and have a safe default. | FR-ADA-01 |
| M7-T03 | Query rewriting | Weak queries are rewritten while keeping identifiers and the original question. | FR-ADA-02 |
| M7-T04 | Context relevance grading | Retrieved context is graded with a measured threshold. | FR-ADA-02 |
| M7-T05 | Conditional graph retrieval | The graph is used for relevant question types, and the decision is recorded. | FR-ADA-01 |
| M7-T06 | Bounded retrieval retries | Tests prove that the workflow always ends within its retry and call limits. | FR-ADA-03 |
| M7-T07 | Citation validation | Citations that do not match the indexed source are rejected. | FR-ADA-04 |
| M7-T08 | Answer faithfulness checks | Unsupported claims are detected, and the checker's error rate is measured. | FR-ADA-05 |
| M7-T09 | Abstention mechanism | Unanswerable questions lead to abstention, and wrong abstentions are measured. | FR-ADA-06 |

**Out of scope:** the final comparison of configurations.

## M8: Incremental indexing

Avoid unnecessary reindexing after repository updates.

| ID | Task | Done when | Requirements |
|---|---|---|---|
| M8-T01 | Commit tracking | The indexed commit and index version of each repository are recorded. | FR-INC-01 |
| M8-T02 | Git diff analysis | Changes between commits are detected. Renames and rewritten history are handled safely. | FR-INC-01 |
| M8-T03 | Added file handling | New files are indexed without touching unchanged files. | FR-INC-02 |
| M8-T04 | Modified file handling | Only changed chunks are embedded again. | FR-INC-02 |
| M8-T05 | Deleted file handling | No chunk, vector or graph node remains for a deleted file. | FR-INC-02, FR-INC-03 |
| M8-T06 | Vector and sparse index updates | Both indexes describe the same version when it is published. | FR-INC-02, FR-INC-04 |
| M8-T07 | Dependency graph updates | Relationships into and out of changed files are resolved again. | FR-INC-03 |
| M8-T08 | Index consistency and recovery tests | An incremental update gives the same result as a full reindex, and a failure midway keeps the old version usable. | FR-INC-04 |

**Out of scope:** automatic updates through GitHub webhooks.

## M9: Multi-language support

Support more languages after Python.

| ID | Task | Done when | Requirements |
|---|---|---|---|
| M9-T01 | Language parser abstraction | The M2 interface supports new languages without changes to its callers. | FR-PAR-06 |
| M9-T02 | JavaScript parser | JavaScript extraction passes its own tests, including common module styles. | FR-PAR-05 |
| M9-T03 | TypeScript parser | TypeScript and TSX extraction passes its own tests. | FR-PAR-05 |
| M9-T04 | Java parser | Java extraction passes its own tests. | FR-PAR-05 |
| M9-T05 | C++ parser | C++ extraction passes its own tests, and preprocessor limits are documented. | FR-PAR-05 |
| M9-T06 | Language-specific chunking | Chunks follow each language's boundaries and stay within token limits. | FR-PAR-06 |
| M9-T07 | Language-specific symbol resolution | Resolution rules exist for each language, and uncertain links are marked. | FR-PAR-06 |
| M9-T08 | Cross-language evaluation | Extraction and retrieval quality are reported separately for each language. | FR-PAR-05 |

**Out of scope:** links between different languages and full compiler-level analysis.

## M10: Evaluation, benchmarking and ablation studies

Make system performance measurable and reproducible. Methods are in
[EVALUATION.md](EVALUATION.md).

| ID | Task | Done when | Requirements |
|---|---|---|---|
| M10-T01 | Select benchmark repositories | The owner approves repositories with suitable licenses, sizes and languages. | FR-EVA-02 |
| M10-T02 | Pin repository commit hashes | Every benchmark repository has a recorded full commit SHA. | FR-EVA-02 |
| M10-T03 | Prepare ground-truth questions | Questions cover every category, with evidence verified by a person. | FR-EVA-02 |
| M10-T04 | Implement retrieval metrics | The M4 metrics are extended to the full benchmark and tested on known examples. | FR-EVA-03 |
| M10-T05 | Compare retrieval baselines | E0 to E6 run with the same dataset, provider, model and settings. | FR-EVA-03 |
| M10-T06 | Evaluate answer correctness | Correctness, faithfulness and abstention are scored, with a manual check of the scoring. | FR-EVA-04 |
| M10-T07 | Evaluate citation accuracy | Cited lines are checked against ground-truth evidence. | FR-EVA-04 |
| M10-T08 | Conduct ablation studies | The effect of each major component is reported with its uncertainty. | FR-EVA-06 |
| M10-T09 | Measure latency and indexing performance | Query, full indexing and incremental indexing times are reported with the hardware used. | FR-EVA-05 |
| M10-T10 | Publish experimental results | Results, including negative ones, can be reproduced from the recorded configuration. | FR-EVA-07 |

**Out of scope:** training or fine-tuning models.

## M11: Complete production-grade backend API

Extend the M6.5 API to cover the whole engine.

| ID | Task | Done when | Requirements |
|---|---|---|---|
| M11-T01 | API schema design | Versioned request and response models are documented in OpenAPI. | FR-API-05 |
| M11-T02 | Repository management endpoints | Repositories can be added, listed, updated, searched and deleted with all their data. | FR-API-02 |
| M11-T03 | Background indexing jobs | Jobs report progress, can be cancelled and recover after a restart. | FR-API-03 |
| M11-T04 | Question-answering endpoint | The endpoint uses the adaptive workflow and returns verified citations. | FR-API-02 |
| M11-T05 | Graph and impact analysis endpoints | Results are bounded in size and include certainty. | FR-API-02 |
| M11-T06 | Streaming responses | Answers stream, and disconnects and errors are handled. | FR-API-04 |
| M11-T07 | Error handling | Errors share one format and expose no internal details. | FR-API-05 |
| M11-T08 | API validation and security | Input is validated, request rates are limited and cross-origin access is restricted. | SEC-09 |
| M11-T09 | API integration tests | Every endpoint has success and failure tests. | FR-API-02, SEC-09 |

**Out of scope:** user accounts.

## M12: Complete frontend application

Extend the M6.5 interface into a developer-friendly application.

| ID | Task | Done when | Requirements |
|---|---|---|---|
| M12-T01 | Repository ingestion page | Users can add, select, update and remove repositories. | FR-UI-02 |
| M12-T02 | Indexing progress dashboard | Progress, failures and index versions are visible. | FR-UI-02 |
| M12-T03 | Chat interface | Streaming answers, history within the session, abstention and errors are displayed clearly. | FR-UI-03 |
| M12-T04 | Syntax-highlighted code viewer | Code from every supported language is displayed safely with line numbers. | FR-UI-03 |
| M12-T05 | Clickable source citations | A citation opens the code viewer at the exact lines. | FR-UI-03 |
| M12-T06 | Interactive dependency graph | Users can explore the graph, and large graphs stay usable. | FR-UI-04 |
| M12-T07 | Impact analysis interface | Affected items are shown with their paths and certainty. | FR-UI-04 |
| M12-T08 | Search and retrieval settings | Users can search code and change supported retrieval settings. | FR-UI-05 |
| M12-T09 | Responsive UI | Main tasks work on desktop and mobile sizes and with a keyboard. | FR-UI-06 |
| M12-T10 | Frontend tests | Component and end-to-end tests cover the main tasks. | FR-UI-02, FR-UI-03 |

**Out of scope:** native mobile applications.

## M13: Security, reliability and deployment

Make the application reliable and deployable. Logging, limits and isolation exist from
earlier milestones. This milestone completes and hardens them.

| ID | Task | Done when | Requirements |
|---|---|---|---|
| M13-T01 | Dockerfiles | Backend and frontend images build reproducibly and run without root access. | NFR-09 |
| M13-T02 | Docker Compose | One command starts the whole application with persistent data. | NFR-09 |
| M13-T03 | Environment configuration | Settings are validated at startup, and no secret is stored in an image. | NFR-09 |
| M13-T04 | Health endpoints | Liveness and dependency readiness are reported separately. | NFR-08 |
| M13-T05 | Structured logging | Logs carry request and job IDs, performance metrics and error tracking, without secrets. | NFR-08 |
| M13-T06 | Resource limits | Memory, CPU, storage and job limits are enforced and tested. | NFR-09, SEC-10 |
| M13-T07 | Repository isolation | Tests show that one repository cannot read or affect another's data. | SEC-10 |
| M13-T08 | Security testing | Hostile repositories, prompt injection and dependency vulnerabilities are tested. | SEC-10 |
| M13-T09 | CI/CD pipeline | The M0 checks are extended with image builds and release steps. | NFR-09 |
| M13-T10 | Deployment and smoke tests | A free cloud deployment is assessed. The chosen deployment passes smoke tests from a clean setup. | NFR-10 |

**Out of scope:** paid infrastructure.

## M14: Documentation, demo and portfolio preparation

Prepare the project for placements and the open-source portfolio.

| ID | Task | Done when | Requirements |
|---|---|---|---|
| M14-T01 | Complete README | A new user can install and run the project from it. | NFR-11 |
| M14-T02 | Architecture documentation | Documents and diagrams match the released code. | NFR-11 |
| M14-T03 | API documentation | Every endpoint has a description and an example. | NFR-11 |
| M14-T04 | Reproducible benchmark report | Every published number links to a recorded result. | NFR-11 |
| M14-T05 | Document limitations | Known technical and evaluation limits are stated. | NFR-11 |
| M14-T06 | Record demo video | The video shows real indexing, cited answers and impact analysis. | NFR-10, NFR-11 |
| M14-T07 | Publish screenshots | Screenshots show the released version. | NFR-11 |
| M14-T08 | Create GitHub release | A version tag has release notes and passes the smoke tests. | NFR-11 |
| M14-T09 | Prepare CV bullet points | Every claim is supported by code or measured results. | NFR-11 |
| M14-T10 | Prepare interview questions | Notes cover the design, trade-offs, failures and results of each major component. | NFR-11 |

**Out of scope:** new product features.
