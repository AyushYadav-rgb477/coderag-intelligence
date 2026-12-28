# CodeRAG Intelligence: Project Context

This is the complete background for the project. It combines the owner's original
master context with the amendments the owner has approved.
Amended passages are marked **[Amended]** and listed in [section 22](#22-approved-amendments).

Working rules for AI assistants are in [AGENTS.md](../AGENTS.md).

## 1. Developer background

The owner is a final-year B.Tech Computer Science and Engineering student building an
individual, open-source project for a CV, technical interviews and a software
engineering portfolio.

Prior exposure: Python, Java, data structures and algorithms, machine learning, deep
learning, transformers, RAG, Git, GitHub, Docker, backend development and CI/CD.

Primary environment: Windows with PowerShell, VS Code, Git, Docker Desktop and WSL Ubuntu.
**[Amended]** The machine is treated as CPU-only.

ChatGPT and Claude are development assistants. The owner is the final decision-maker.

## 2. Project identity

- Project name: CodeRAG Intelligence
- GitHub repository: `coderag-intelligence`
- Type: individual, open-source, full-stack AI application
- Domain: Retrieval-Augmented Generation, information retrieval, code intelligence and
  software engineering
- Target users: software developers
- Target roles: Software Development Engineer, AI Engineer and ML Engineer
- Budget target: zero monetary cost wherever feasible
- Approach: continuous, milestone-based development
- **[Amended]** License: MIT for original project code. Third-party dependencies, models,
  datasets and indexed repositories keep their own licenses, which must be respected.

There is no fixed deadline. Important features must not be removed merely to reduce
development time.

## 3. Problem statement

Developers working with unfamiliar repositories often struggle to understand large
codebases, execution flows, dependencies, architectural decisions and the potential impact
of code changes. Traditional keyword search is insufficient for complex natural-language
questions about source code.

The objective is an intelligent codebase understanding platform that combines semantic
retrieval, lexical retrieval, static code analysis, dependency graphs and large language
models.

## 4. Objectives

Build a system that can:

- Ingest public GitHub repositories.
- Parse source code using Abstract Syntax Trees.
- Extract functions, classes, imports, symbols and relationships.
- Generate intelligent code chunks.
- Index source code using dense embeddings and sparse retrieval.
- Combine semantic and lexical search.
- Rerank retrieved code snippets.
- Construct dependency and function call graphs.
- Analyze possible change impact.
- Answer natural-language questions about repositories.
- Provide verifiable file and line-level source citations.
- Adapt retrieval when evidence is insufficient.
- Verify generated answers against retrieved evidence.
- Abstain when reliable answers cannot be generated.
- Incrementally update indexes after repository changes.
- Support multiple programming languages.
- Provide a developer-friendly web interface, including a repository dashboard, chat, code
  viewer and graph visualization.
- Evaluate retrieval and generation performance systematically.

## 5. Example user questions

- How is authentication implemented in this repository?
- What is the execution flow of the login API?
- Where is the database connection established?
- Which functions call this function?
- Which modules depend on this class?
- What files might be affected if this function is modified?
- How does error handling work?
- Where are API requests validated?
- How does data flow between different services?

Static analysis results must be described as potential dependencies or possible execution
paths when exact runtime behavior cannot be determined.

## 6. Technology stack

| Area | Technology |
|---|---|
| Backend | Python 3.12, FastAPI, Pydantic |
| Frontend | React, TypeScript, Vite, Tailwind CSS, React Flow |
| Repository management | GitPython |
| Parsing | Tree-sitter |
| Embeddings | Sentence Transformers, initially `BAAI/bge-small-en-v1.5` |
| Vector database | Qdrant |
| Sparse retrieval | BM25 |
| Rank fusion | Reciprocal Rank Fusion |
| Reranking | Cross-encoder, initially `cross-encoder/ms-marco-MiniLM-L-6-v2` |
| Graph processing | NetworkX |
| Metadata database | PostgreSQL |
| RAG orchestration | LangGraph |
| LLM access | Configurable provider abstraction |
| Testing and linting | Pytest, Vitest, Ruff |
| Containers and CI | Docker, Docker Compose, GitHub Actions |

Verify dependency compatibility, model availability and provider limits before
implementation. Technology decisions may change only after the alternatives, rationale and
consequences have been discussed with the owner.

**[Amended]** Approved technical decisions:

- **LLM providers:** use a provider-independent interface. Groq can be the primary
  provider, Ollama an optional local provider, and a mock provider serves automated tests.
  Verify actual Groq account limits and supported models before choosing a model. Do not
  hardcode deprecated models.
- **Local models:** benchmark smaller quantized Ollama models before committing to local
  inference. Do not assume large models run efficiently on a CPU-only machine.
- **Response caching:** cache where appropriate. Cache keys include the model, prompt
  configuration, retrieval configuration and relevant index version.
- **Storage:** keep the responsibilities of PostgreSQL, Qdrant, BM25, NetworkX and the
  filesystem clearly separated.
- **PostgreSQL:** introduce it in M1 with minimal repository and commit metadata, and use
  database migrations for later schema changes.
- **Python:** manage Python 3.12 and lockfiles through `uv`. Leave the owner's existing
  Python 3.14 installation in place.
- **CPU compatibility:** development and tests must work without a GPU.
- **Deployment:** if fully free cloud deployment is not practical, use a reproducible local
  Docker Compose deployment and a recorded demonstration. Limited free hosting is not a
  reason to remove features.

## 7. System architecture

### Repository ingestion pipeline

GitHub repository URL → URL validation → repository cloning → file filtering → language
detection → AST parsing → intelligent chunking → metadata extraction → embedding
generation → vector indexing → sparse indexing → dependency graph construction.

**[Amended]** Source extraction and hashing must be deterministic. Disable automatic
line-ending conversion for ingestion clones without changing the owner's global Git
configuration.

### Query processing pipeline

User question → query classification → dense retrieval → sparse retrieval → conditional
graph retrieval → Reciprocal Rank Fusion → cross-encoder reranking → context relevance
grading → conditional query rewriting → context assembly → LLM generation → citation
validation → answer grounding checks → final answer or abstention.

Retrieval retries must be bounded to prevent infinite loops and uncontrolled API usage.

### Incremental indexing pipeline

Repository update → commit comparison → detect added, modified and deleted files → update
affected chunks → update embeddings and sparse index → update dependency graph → validate
index consistency → publish new index version.

**[Amended]** Design stable chunk identities, content hashes, source versions and
embedding/chunker version metadata during M2 and M3, so that M8 can rely on them.

## 8. Code analysis requirements

Implement Python support first, followed by JavaScript, TypeScript, Java and C++. Each
supported language must have an appropriate parser and language-specific tests.

Extract functions, classes, methods, imports, symbols, source ranges and dependency
relationships wherever feasible.

Clearly distinguish syntactically detected relationships from resolved relationships. Do
not claim that static analysis can determine every runtime dependency.

**[Amended]** Chunking must be AST-aware and tokenizer-aware. Respect the embedding model's
token limit, including metadata and special tokens. Preserve source locations, symbol
information and logical code boundaries.

## 9. Retrieval requirements

Implement:

- Dense semantic retrieval.
- BM25 lexical retrieval.
- Identifier-aware tokenization.
- Reciprocal Rank Fusion.
- Cross-encoder reranking.
- Repository-level metadata filtering.
- Graph-based context expansion.
- Configurable top-k retrieval.
- Context token budget management.

Keep retrieval components modular so that individual strategies can be evaluated
independently.

**[Amended]** Measure the MS MARCO reranker's actual contribution. Do not assume that it
improves code retrieval.

## 10. Citation requirements

Every source citation should include:

- Repository identifier.
- Commit SHA.
- Relative file path.
- Start line and end line.
- Relevant source snippet.
- Commit-specific GitHub source URL when available.

Citations must refer to actual indexed source code. Never fabricate file paths, line
numbers or source evidence.

## 11. Dependency graph requirements

Represent code entities as graph nodes and relationships as typed edges.

- Potential node types: Repository, Directory, File, Module, Class, Function, Method.
- Potential edge types: `CONTAINS`, `IMPORTS`, `CALLS`, `INHERITS`, `REFERENCES`.

Support reverse dependency traversal, multi-hop retrieval and potential change impact
analysis. Track unresolved or uncertain relationships explicitly.

## 12. Evaluation requirements

Prepare a manually verified benchmark dataset using public repositories pinned to specific
commits. Include factual, architectural, execution-flow, dependency, impact-analysis and
unanswerable questions.

Compare these configurations:

| ID | Configuration |
|---|---|
| E0 | Closed-book LLM without retrieval |
| E1 | BM25-only RAG |
| E2 | Dense-only RAG |
| E3 | Hybrid RAG using Reciprocal Rank Fusion |
| E4 | Hybrid RAG with cross-encoder reranking |
| E5 | Graph-enhanced RAG |
| E6 | Adaptive Hybrid RAG |

Measure Recall@K, Precision@K, Mean Reciprocal Rank, nDCG where graded relevance is
available, answer correctness, answer faithfulness, citation accuracy, abstention accuracy,
query latency, indexing latency and incremental indexing performance.

Use consistent datasets and generation settings across comparable experiments. Conduct
ablation studies to determine the contribution of individual components. Do not fabricate
results or claim improvements before measuring them.

**[Amended]** Do not silently mix results from different LLM providers or models in a
controlled evaluation. Evaluation planning begins in M0, with component-level testing and
measurement throughout development.

## 13. Development milestones

**[Amended]** The approved sequence is:

| Milestone | Scope |
|---|---|
| M0 | Project foundation and engineering standards |
| M1 | Repository ingestion and PostgreSQL metadata |
| M2 | AST parsing and intelligent code chunking |
| M3 | Embeddings and vector indexing |
| M4 | Hybrid retrieval and reranking |
| M5 | Dependency graph and impact analysis |
| M6 | Basic RAG with source-grounded citations |
| M6.5 | End-to-end vertical slice |
| M7 | Adaptive RAG and answer verification |
| M8 | Incremental indexing |
| M9 | Multi-language support |
| M10 | Evaluation, benchmarking and ablation studies |
| M11 | Complete production-grade backend API |
| M12 | Complete frontend application |
| M13 | Security, reliability and deployment |
| M14 | Documentation, demo and portfolio preparation |

M6.5 includes a minimal FastAPI backend, a repository indexing interface, a basic React chat
interface, source-grounded question answering, file and line-level citations, and end-to-end
integration tests. M11 and M12 extend that implementation instead of unnecessarily
rebuilding it.

Each milestone must be divided into independently testable GitHub issues. Add tests
throughout development rather than postponing them until the end.

## 14. Engineering standards

- Use a modular and maintainable architecture with separation of concerns.
- Use Python type hints and TypeScript types.
- Avoid unnecessary abstractions and dependencies.
- Write unit tests and integration tests.
- Keep secrets in environment variables and maintain an accurate `.env.example`.
- Never commit API keys, credentials or secrets.
- Use structured logging and meaningful error handling.
- Pin compatible dependencies using lockfiles and keep development reproducible.
- Do not introduce unrelated changes.
- Never silently modify existing requirements.
- Do not claim that tests passed unless they were actually executed successfully.

## 15. Security requirements

- Treat repository contents as untrusted data.
- Never execute arbitrary code from ingested repositories.
- Protect ingestion against unsafe URLs, path traversal, symlink escapes, oversized files,
  excessive repository sizes and resource exhaustion.
- Do not allow instructions embedded in source code, documentation or retrieved context to
  override application instructions.
- Isolate repository data and retrieval results.
- Apply bounded timeouts, retries and resource limits.

## 16. Git and GitHub workflow

`main` received one bootstrap commit containing the license and `.gitignore`. Everything
after it goes through feature branches and pull requests.

- Every substantial task has a GitHub issue.
- Work on one clearly defined issue at a time, on a dedicated branch.
- Use meaningful conventional commit messages.
- Reference the relevant issue in pull requests.
- Run tests and lint checks before requesting a merge.
- Keep `main` stable, and do not push to it directly.
- Do not merge, delete branches or perform destructive operations without the owner's
  approval.
- **[Amended]** Use one pull request per issue, merge only with merge commits, and never
  force-push any branch.
- Do not add AI co-author trailers or automated AI attribution to commits or
  **[Amended]** pull requests.

**[Amended]** `main` is protected: pull requests are required, force pushes and deletion are
blocked, and there is no administrator bypass. The full rules are in
[CONTRIBUTING.md](../CONTRIBUTING.md). Reviewer approval is not required because
this is an individual project. CI checks become required once issue 6 establishes them.

## 17. Shared project context

The GitHub repository is the single source of truth. Both assistants must consult its
current state before proposing or implementing changes. Chat history must not override
documented and approved decisions.

**[Amended]** The authority for each kind of information, and the purpose of each shared
file, is defined in [AGENTS.md](../AGENTS.md#sources-of-authority).

## 18. AI collaboration

ChatGPT primarily assists with architecture, planning, concept explanations, algorithm
selection, research methodology, code review and interview preparation.

Claude primarily assists with implementation, repository inspection, file modifications,
testing, integration and debugging.

These roles may be exchanged when appropriate. Both assistants must not modify the same task
concurrently without coordination. The steps to follow before and after a task are in
[AGENTS.md](../AGENTS.md).

## 19. Learning requirements

The project is intended to demonstrate the owner's technical knowledge, not merely to
produce a finished application.

- Before implementing a major component, explain its purpose, underlying concepts and
  architectural trade-offs.
- Provide commands appropriate for the owner's development environment.
- Explain important code blocks and algorithms so the owner can independently understand and
  defend them in interviews.
- Do not overwhelm the owner with multiple unrelated tasks at once.

## 20. Definition of done

A task is complete only when:

- Its acceptance criteria are satisfied.
- Relevant code is implemented and appropriate tests exist.
- Tests and lint checks have been executed, and actual results are documented.
- Security and failure cases have been considered.
- Relevant documentation is updated.
- Known limitations are disclosed.
- The owner has reviewed the result.

## 21. Final deliverables

- Public GitHub repository and working full-stack application.
- Hybrid RAG engine, dependency graph engine and adaptive RAG workflow.
- Incremental indexing engine and multi-language parsers.
- Evaluation dataset and benchmark report.
- Architecture documentation and automated tests.
- Docker configuration and CI/CD pipeline.
- Demo video and interview preparation notes.

## 22. Approved amendments

The owner approved these changes to the original context on 2026-12-27, except where another
date is given. No planned feature was removed.

| Area | Change | Section |
|---|---|---|
| Licensing | MIT for original code; third-party licenses respected | 2 |
| LLM access | Groq, optional Ollama and mock providers behind one interface; caching rules | 6 |
| Storage | PostgreSQL starts in M1 with migrations; responsibilities separated | 6 |
| Environment | `uv`, Python 3.12 and CPU compatibility | 1, 6 |
| Deployment | Local Docker Compose and a recorded demo as the fallback | 6 |
| Ingestion | Deterministic extraction without line-ending conversion | 7 |
| Index design | Stable identities, hashes and versions designed in M2 and M3 | 7 |
| Chunking | Tokenizer-aware, within the embedding model's limit | 8 |
| Evaluation | Reranker measured, providers not mixed, planning starts in M0 | 9, 12 |
| Roadmap | M6.5 added; M11 and M12 extend it | 13 |
| Workflow | Branch protection rules; no AI attribution in pull requests either | 16 |
| Merging | One pull request per issue, merge commits only, no force pushes (2026-12-28) | 16 |
| Tracking | GitHub Issues and Milestones hold status | 17 |
