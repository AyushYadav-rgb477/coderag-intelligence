# ADR 0005: Provider-independent LLM interface

- **Status:** Accepted
- **Date:** 2026-12-28

## Context

Provider limits, prices and models change. Groq's deprecations page, for example, lists a
shutdown date of 2026-08-16 for two Llama models that were once common choices. Tests must also
run without API keys.

## Decision

Define a small interface owned by this project. A request contains messages, an exact model,
generation settings, a timeout and an optional output schema. A response contains the text,
finish reason, token usage, provider and exact model.

| Provider | Use |
|---|---|
| Groq | Primary candidate for the application |
| Ollama | Optional local provider |
| Mock | Automated tests, with fixed and inspectable responses |

1. The provider and model come from configuration. No model name is hardcoded in application
   logic.
2. Every provider raises the same error types: authentication, rate limit, timeout, unavailable
   and invalid response.
3. Timeouts and retries are bounded. A rate limit response respects the provider's wait time up
   to a maximum.
4. There is no automatic fallback to another provider or model. A silent change would make
   answers and evaluation results misleading.
5. All providers pass the same set of interface tests. Tests that call a real provider are
   optional and never run in normal CI.

## Alternatives

- **Use the Groq library directly everywhere:** faster to start, but ties prompts, errors and
  tests to one provider.
- **LangChain chat models or LiteLLM:** support many providers, but add a large dependency and
  hide details that the project needs to control and explain. LangGraph works without them.
- **Automatic fallback:** improves availability, but conflicts with controlled evaluation.

## Consequences

- The project maintains a small adapter for each provider.
- Structured output support differs between models, so output is always validated by the
  application.
- Streaming is added to the interface in M11.
- **Open:** Groq account limits, the final model and the speed of small Ollama models are not
  verified. M6 settles them in a separate ADR.
