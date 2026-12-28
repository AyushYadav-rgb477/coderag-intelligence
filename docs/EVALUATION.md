# Evaluation Plan

How the project measures retrieval and answer quality. This is a plan: no experiment has been
run and it contains no results. The final evaluation takes place in M10, and components are
measured from M1 onwards.

## Questions to answer

1. Does hybrid retrieval find the right code more often than BM25 or dense retrieval alone?
2. Does a reranker trained on web search data help with code?
3. Does the dependency graph help with dependency, execution-flow and impact questions?
4. Does adaptive retrieval improve reliability enough to justify its latency and LLM calls?
5. How often does the system answer when it should abstain, or abstain when it should answer?

## Experiments

| ID | Configuration | BM25 | Dense | Rerank | Graph | Adaptive |
|---|---|---|---|---|---|---|
| E0 | Closed-book LLM | No | No | No | No | No |
| E1 | Sparse RAG | Yes | No | No | No | No |
| E2 | Dense RAG | No | Yes | No | No | No |
| E3 | Hybrid RAG with RRF | Yes | Yes | No | No | No |
| E4 | Reranked RAG | Yes | Yes | Yes | No | No |
| E5 | Graph-enhanced RAG | Yes | Yes | Yes | Yes | No |
| E6 | Adaptive Hybrid RAG | Yes | Yes | Yes | Yes | Yes |

Each step from E3 to E6 adds one component, which shows its contribution in that order. The
ablation study also removes single components from E6, because components can interact. If
reranking does not help in E4, the owner decides whether E5 and E6 are also run without it.

## Dataset

### Question categories

| Category | Example |
|---|---|
| Code localization | Where is authentication implemented? |
| Function understanding | What does this function return? |
| Execution flow | How does a login request get processed? |
| Dependency analysis | Which modules import this class? |
| Impact analysis | Which functions might be affected by this change? |
| Architecture | How do the application services communicate? |
| Unanswerable | A question whose answer is not in the repository |

### Rules

- Use public repositories pinned to a full commit SHA, and respect their licenses.
- A person verifies every question, reference answer and evidence location. An LLM may suggest
  questions but cannot approve them.
- Record evidence as file paths and line ranges, so changes to chunking do not invalidate the
  dataset. Grade relevance where nDCG is reported.
- Keep separate development and test sets that use different repositories. Tune only on the
  development set, and freeze the test set before the final runs.
- Include less well-known repositories. An LLM may already know popular ones, and E0 shows how
  much it can answer without retrieval.

### Proposed size

At least 60 test questions, spread across the seven categories and at least three
repositories. The languages added in M9 must be represented. The owner approves the exact size
and repositories in M10. With 60 questions, only fairly large differences can be shown
reliably, so more questions are better if manual verification allows it.

## Metrics

| Area | Metric | Meaning |
|---|---|---|
| Retrieval | Recall@K | Share of the relevant evidence found in the top K |
| Retrieval | Precision@K | Share of the top K that is relevant |
| Retrieval | MRR | How early the first relevant result appears |
| Retrieval | nDCG@K | Ranking quality with graded relevance |
| Answer | Correctness | Agreement with the verified reference answer |
| Answer | Faithfulness | Share of claims supported by the supplied context |
| Answer | Citation accuracy | Share of citations that are valid and support their claim |
| Answer | Abstention accuracy | Correct abstentions, with false answers and false abstentions shown separately |
| Performance | Query latency | Median and 95th percentile, overall and by stage |
| Performance | Indexing latency | Time and throughput for a full index |
| Performance | Incremental indexing | Time and embedded chunks compared with a full reindex |

A retrieved chunk is relevant when it overlaps the evidence lines. The exact overlap rule is
fixed in M4 before strategies are compared. Retrieval metrics do not apply to E0 or to
unanswerable questions.

An LLM judge may score correctness and faithfulness. A person must score a random sample as
well, and the report includes the agreement between them.

## Controlled comparison rules

- Use the same questions, commits, chunks, context budget, prompts and generation settings
  across comparable experiments. State any unavoidable difference, such as E0 having no context.
- Use one provider and one exact model for all compared answers. Never fall back silently to
  another provider or model. If the provider fails, stop and resume later with the same model.
- If a provider changes or withdraws the model during an experiment, run the whole comparison
  again.
- Cached answers are allowed only when the full cache key matches. Never use cached runs to
  measure latency.
- Record failed and refused requests instead of dropping them.
- Report uncertainty, such as bootstrap confidence intervals over paired questions.
- Report negative results, and never claim an improvement that was not measured.

Each run records the Git commit, dataset version, index version, full configuration, provider,
exact model, prompt version, random seed where supported, dependency lockfile hash, hardware
and date.

## Provider limits

E0 to E6 with 60 questions need at least 420 generated answers. Judging and the extra steps in
E6 add more requests. Groq's documentation gave conflicting limits when it was checked on
2026-12-27, and one page listed 100 requests per day for some models. At that rate the answers
alone would take more than four days.

Before M10, therefore:

1. Confirm the real limits in the owner's Groq account.
2. Calculate the total requests and tokens.
3. Make runs resumable, so that a daily limit does not lose completed work.
4. Measure whether a small local Ollama model is a practical alternative for a complete run.

Retrieval metrics need no LLM for E1 to E5, so they can run without these limits.

## Measurement during development

| Milestone | Measure |
|---|---|
| M1 | Clone and filtering time, and repeatability of content hashes |
| M2 | Extraction accuracy on fixtures, chunk token distribution and exact line ranges |
| M3 | Embedding throughput on CPU, index size and first dense retrieval results |
| M4 | BM25, dense, hybrid and reranked retrieval on the development set |
| M5 | Precision and recall of graph edges, and the effect of graph expansion |
| M6 | Citation validity, token use and provider latency |
| M6.5 | End-to-end latency of indexing and answering |
| M7 | Classification, grading, faithfulness and abstention error rates |
| M8 | Incremental time compared with a full reindex, and equality of the results |
| M9 | Extraction and retrieval quality for each language |

Development results guide decisions. They are not final benchmark claims.

## Known limits of this plan

- A small, manually written dataset cannot represent every codebase.
- The project owner writes both the system and the questions, which can introduce bias.
- Hosted models can change without notice, so exact answers may not be reproducible.
- Latency results apply only to the recorded hardware.
