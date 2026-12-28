# ADR 0004: Docker Compose deployment first

- **Status:** Accepted
- **Date:** 2026-12-28

## Context

The full application needs PostgreSQL, Qdrant, an API, a worker, a frontend and two local
models. The budget target is zero. Free hosting plans often limit memory and storage, and their
terms can change.

## Decision

1. A local Docker Compose deployment is the supported deployment.
2. A recorded demonstration shows the application working.
3. M13 checks current free cloud options. A public deployment is added if one can run the
   application safely at no cost.
4. Features are not removed to fit a free hosting plan.

Compose starts small: PostgreSQL in M1 and Qdrant in M3, both for development. M13 adds the
application containers. Until then the backend and frontend run directly on the machine.

## Alternatives

- **Free cloud hosting as the main target:** easy to share, but could force design choices based
  on temporary limits.
- **Kubernetes:** unnecessary for one machine and a single developer.
- **Paid hosting:** conflicts with the budget target.

## Consequences

- Anyone with Docker can reproduce the application.
- Reviewers may not have a live link and may rely on the video.
- Published ports are limited to the local machine unless a secured public deployment is
  approved, because the application has no user accounts.
