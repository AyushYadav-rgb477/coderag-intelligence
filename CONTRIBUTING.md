# Contributing

These rules apply to every change, whether a person or an AI assistant makes it.

## Workflow

One issue, one branch, one pull request.

1. Open or pick one GitHub issue with clear acceptance criteria.
2. Create a branch for it from an up-to-date `main`.
3. Commit small, focused changes with their tests and documentation.
4. Run the relevant tests and lint checks locally.
5. Open one pull request that closes the issue.
6. Fix review comments and failing checks on the same branch.
7. Merge with a merge commit after the owner approves.

A pull request must not cover several issues. If an issue is too large for one reviewable
pull request, split it into smaller issues first. Put unrelated fixes in their own issue.

## Branches

- Never commit or push directly to `main`.
- Name branches `<type>/<short-description>`, such as `feat/repository-ingestion`.
- Keep branches short-lived.
- To bring in newer changes, merge `main` into the branch. Do not rebase or amend commits
  that have already been pushed.
- Never force-push, on any branch. This includes `--force-with-lease`.
- Delete a branch only after its pull request is merged and the owner agrees.

## Commits

Use [Conventional Commits](https://www.conventionalcommits.org/en/v1.0.0/):
`<type>(<optional scope>): <summary>`, for example `feat(ingestion): validate repository URLs`.

| Type | Use for |
|---|---|
| `feat` | New behavior |
| `fix` | Bug fixes |
| `docs` | Documentation |
| `test` | Tests only |
| `refactor` | Code changes that keep behavior the same |
| `perf` | Performance improvements |
| `build` | Dependencies and build configuration |
| `ci` | CI workflows |
| `chore` | Other maintenance |

- Make each commit one logical change. Merge commits keep every commit in `main`'s history,
  so avoid messages such as "wip" or "fix again".
- Write the summary in the imperative mood and explain the reason in the body when needed.
- Commit as the human owner, using a GitHub noreply email. Never name an AI assistant as
  author, committer or co-author, and add no AI attribution to commits or pull requests.
- Never commit secrets. If one is pushed, revoke it immediately, then tell the owner.

## Bug fixes

Show that a test fails because of the bug before fixing it:

1. Commit a test that reproduces the bug, push it and let CI finish. CI must fail because of
   that test, not because of a lint, type or build error.
2. Commit the fix, push it and let CI finish. The same test must pass.
3. Name both commits, the test, and the file and line of the cause in the pull request.

If a test is not practical, explain why in the pull request. Do not add deliberate failures to
features, documentation or other changes.

## Pull requests

- Give the pull request a conventional title and put `Closes #<issue>` in its description.
- Fill in the pull request template with the observable change, the actual check results and any
  known limitations.
- Review the full diff yourself before asking for a review.
- Keep the pull request small enough to review properly.
- Merge only when required checks pass, review comments are resolved and the owner has
  explicitly approved.

## Merging and rollback

- Use **Create a merge commit**. Squash and rebase merges are not allowed.
- Undo a merged change with `git revert` in a new pull request. Never rewrite history.
- Urgent fixes follow the same process.
- Mark releases with version tags that follow [Semantic Versioning](https://semver.org/).
  Never move or reuse a published tag.

## What GitHub enforces

- `main` accepts changes only through pull requests, and it cannot be deleted.
- Merge commits are the only merge method available.
- Force pushes are blocked on every branch.
- Review comments must be resolved before merging.
- Nobody can bypass these rules, including administrators.
- Push protection rejects pushes that contain a recognized secret. Remove the secret instead of
  bypassing the block.
- The `Backend`, `Frontend` and `Secret scan` checks must pass on an up-to-date branch.
