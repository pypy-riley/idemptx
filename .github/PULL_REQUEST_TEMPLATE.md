## Summary

<!-- What this changes and why. Link the issue it fixes, e.g. "Fixes #12". -->

## Checklist

<!-- See CONTRIBUTING.md. Leave unchecked what does not apply, and say why. -->

- [ ] The title follows [Conventional Commits](https://www.conventionalcommits.org/) (`fix: ...`, `feat!: ...` for a
      breaking change): pull requests are squash-merged, so it becomes the commit title on `main`.
- [ ] Tests cover the change, and `make test` passes. A change to the lock, the cache reads or writes, waiting for a
      result, `key_scope` or a backend is tested under concurrency, with the sync and the async backends, and orders
      the race with events or hooks rather than `sleep`. A change to how a request handles a cancellation is tested
      with the server's `Task.cancel()`, with an anyio cancel scope, and with `asyncio.run` cancelling every task as the
      event loop shuts down. The storage keys pinned in
      `tests/test_storage_keys.py`, and the storage keys and signatures pinned in `tests/test_request_headers.py`, pass
      unchanged. A change to the values of redis-py that a Redis backend accepts, or a command that it starts to use,
      updates the table of `tests/test_redis_replies.py` and the accepted values in `docs/redis-compatibility.md`. The
      `WATCH`/`MULTI` fallback of the lock sends no read or command of a transaction on a connection that had to connect
      again after its `WATCH`. While the client's settings stay as they are, it gives up after a few connection problems
      (refusals, and connections that failed during the transaction) whatever error comes out of them, but never for a
      watched key that changed, and lets the client's retry policy send nothing again. It gives the connection back as
      redis-py has it, with a retry policy set during the transaction kept. A change to
      `@coalesce` keeps its invariants (AGENTS.md, "Coalescing"): no response for a request with
      another key or that arrived once it was handed out, no shared exception or `Set-Cookie`, no coalescing of a
      request with an `Idempotency-Key`, one deadline per request; with Redis, no response across namespaces,
      prefixes, routes or Redis servers, and no request that fails because Redis does; and it is tested with
      `async def` and plain `def` endpoints and both ways a request gets cancelled, and, with Redis, on the sync and
      the async adapter of a real Redis, and on one that runs no scripts.
- [ ] `make lint` and `make typecheck` pass. A change to a public signature updates `tests/typing/`.
- [ ] A user-visible change (behavior, public API, options, dependencies, supported versions) has an entry under
      `## [Unreleased]` in `CHANGELOG.md`; a breaking change is also under "Breaking changes", with the steps users
      must take.
- [ ] The documentation matches the change (`docs/`, README.md, CONTRIBUTING.md, docstrings): the details of a
      contract are in its page of `docs/`, and `README.md` changed too where something it says no longer holds or
      users must be warned before they read `docs/`. If `README.md` changed, every `README.<language>.md` translates
      the change and names the new hash in its first line, and `make check-translations` passes. A change to a
      summary of `README.md` adds no guarantee that holds only under conditions, and keeps each warning that
      "Summaries and warnings of the README" in CONTRIBUTING.md lists, in every translation too.
- [ ] If a Markdown file changed, `make check-links` passes.
- [ ] No anchor was taken out of `scripts/published_anchors.json`, which `make check-links` cannot notice, and the
      anchor of each heading added to `README.md`, a `README.<language>.md` or a page of `docs/` other than
      `readme-translations.md` was added to it.
- [ ] A change to behavior, defaults, response headers or the public API passes `make example`, and updates the
      payments example (its code, its README, the expectations in `client.py`) where they no longer hold.
- [ ] A change that adds, removes or renames a job of `.github/workflows/ci.yml`, or changes a job's matrix, says so
      in the summary, so that a maintainer updates the required checks of the ruleset that protects `main`.
