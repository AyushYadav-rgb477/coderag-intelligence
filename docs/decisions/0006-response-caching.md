# ADR 0006: Response caching

- **Status:** Accepted
- **Date:** 2026-12-28

## Context

Free LLM limits are small, and development and evaluation repeat many identical requests. An
incorrect cache could return an answer about old code or from a different model.

## Decision

Cache completed LLM responses in PostgreSQL. The key is a SHA-256 hash of a canonical JSON
document that contains:

- Cache format version.
- Provider and exact model.
- Generation settings, such as temperature, token limit and output schema.
- Prompt configuration version.
- Hash of the complete rendered messages.
- Retrieval configuration.
- Repository and index version.

1. Any difference in these values is a cache miss.
2. Errors, refusals caused by limits and incomplete responses are not cached.
3. A cached response is marked as cached, and its original provider, model and time are kept.
4. Caching can be turned off for each request. Latency measurements always turn it off.
5. Entries have a maximum age and are deleted with their repository.
6. Citation and answer checks run on cached responses too.

## Alternatives

- **Use only the question as the key:** more hits, but returns wrong answers after any change.
- **Reuse answers for similar questions:** small wording changes can alter the meaning of a
  technical question.
- **Redis:** fast, but another service. A PostgreSQL lookup is already much faster than an LLM
  call.

## Consequences

- Retrieval still runs before the cache is checked, because the key includes the rendered
  messages. The cache saves LLM calls, not retrieval time.
- A new index version causes misses even when the relevant code did not change. This is safe but
  not optimal.
- With a temperature above zero, the cache repeats one sample. Evaluation reports must say so.
