# Contributing

## Development

```bash
make install    # poetry install (runtime + dev dependencies)
make test       # pytest
make test-cov   # pytest with a coverage report of missing lines
make lint       # ruff check
make format     # ruff format
```

Tests use an in-memory backend and fakeredis. To also run every backend test against a real Redis server, point
`IDEMPTX_TEST_REDIS_URL` at one; each test uses its own key prefix and deletes its keys afterwards:

```bash
IDEMPTX_TEST_REDIS_URL=redis://localhost:6379/0 make test
```

CI (`.github/workflows/ci.yml`) runs lint, the tests on Python 3.10–3.13 against a real Redis service, and a build
whose wheel is installed into a clean virtualenv and imported.

## Branches, commits and pull requests

Name branches `<type>/<kebab-case-description>`. The type is the
[Conventional Commits](https://www.conventionalcommits.org/) type of the change: `feat`, `fix`, `docs`, `build`, `ci`,
`test`, `refactor` or `chore`, plus `release` for a branch that bumps the version for a release. For example:
`feat/in-memory-backend`, `docs/clarify-response-model-limitation`, `release/0.2.2`.

Write commit messages in English following Conventional Commits, with an optional scope. Mark a breaking change with
`!` after the type or scope:

```text
feat(redis): allow passing redis instance into RedisBackend and AsyncRedisBackend
docs: clarify limitation with response_model in README
build!: fix package metadata, add HTTP error handlers, CI and PyPI release workflow
```

Open pull requests against `main`, with a title in the same Conventional Commits form. Merge them with
**Squash and merge**, and before confirming make sure the squash commit title is the pull request title: for a pull
request with a single commit, GitHub may fill in that commit's title instead. Delete the branch once it is merged.

## Releasing

Releases are published by `.github/workflows/release.yml` when a `v*` tag is pushed. It uses
[PyPI Trusted Publishing](https://docs.pypi.org/trusted-publishers/), so no API token or secret is stored anywhere.

### Steps

1. Set the new version and merge it to `main` through a pull request:

   ```bash
   poetry version 0.3.0       # or: poetry version minor / patch / 0.3.0rc1
   ```

2. Tag the merged commit on `main` with `v` followed by exactly the version in `pyproject.toml`, and push the tag:

   ```bash
   git switch main && git pull
   git tag v0.3.0
   git push origin v0.3.0
   ```

3. The Release workflow then:
   1. runs the full CI pipeline (lint, tests, wheel smoke test);
   2. checks that the tag without its `v` equals the `pyproject.toml` version, and fails otherwise;
   3. builds the sdist and wheel;
   4. waits for approval of the `pypi` environment;
   5. publishes to PyPI;
   6. creates a GitHub Release for the tag with generated notes and the distributions attached. Tags such as
      `v0.3.0a1`, `v0.3.0b1`, `v0.3.0rc1` or `v0.3.0.dev1` are marked as pre-releases.

4. Approve the deployment: open the workflow run under **Actions**, click **Review deployments**, select `pypi`
   and approve.

If the tag does not match the version, delete it (`git push origin :refs/tags/v0.3.0` and `git tag -d v0.3.0`), fix
the version on `main`, and tag again. PyPI never accepts the same version twice, so a version that was published
cannot be re-released: bump it instead.

### One-time setup

**PyPI**: on the `idemptx` project, go to **Manage → Publishing** and add a GitHub Trusted Publisher:

| Field             | Value         |
|-------------------|---------------|
| Owner             | `pypy-riley`  |
| Repository name   | `idemptx`     |
| Workflow name     | `release.yml` |
| Environment name  | `pypi`        |

**GitHub**: in the repository's **Settings → Environments**, create an environment named `pypi` and add the
maintainers who approve releases under **Required reviewers**. Optionally, under **Deployment branches and tags**,
allow only tags matching `v*`.

### Manual fallback

`make publish` still builds and uploads from your machine with `poetry publish`. Use it only if the workflow cannot
run; it needs a PyPI API token configured for Poetry (`poetry config pypi-token.pypi <token>`).
