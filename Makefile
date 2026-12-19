.PHONY: install check-env test test-cov lint typecheck format check-translations check-links example build publish clean

install:
	poetry install

# Fail fast with a clear message instead of "Command not found: pytest" (and without
# letting `poetry run` create an empty virtualenv) when `make install` has not been run.
check-env:
	@command -v poetry >/dev/null 2>&1 || { echo "error: poetry is not installed, see https://python-poetry.org/docs/#installation" >&2; exit 1; }
	@if [ -z "$$(poetry env info --path 2>/dev/null)" ] || ! poetry run python -c 'import pytest, pytest_asyncio, pytest_cov, ruff, mypy' >/dev/null 2>&1; then \
		echo "error: dev dependencies are not installed. Run 'make install' first." >&2; \
		exit 1; \
	fi

test: check-env
	poetry run pytest tests/

# Also writes coverage.xml, which CI uploads to Codecov (see "Coverage" in CONTRIBUTING.md).
test-cov: check-env
	poetry run pytest --cov=idemptx --cov-report=term-missing --cov-report=xml tests/

lint: check-env
	poetry run ruff check src tests scripts examples

# mypy --strict on the type checking cases in tests/typing and on examples/ (configured under [tool.mypy] in
# pyproject.toml).
typecheck: check-env
	poetry run mypy

format: check-env
	poetry run ruff format src tests scripts examples

# Fails when a README.<language>.md was not translated from the current README.md (see CONTRIBUTING.md).
# Needs only Python's standard library, not `make install`.
check-translations:
	python3 scripts/check_readme_translations.py

# Fails when a link or an anchor of a Markdown file of the repository is broken (see "Documentation" in
# CONTRIBUTING.md). Needs cmarkgfm, which renders the files and which `make install` leaves out.
check-links: check-env
	@poetry run python -c 'import cmarkgfm' >/dev/null 2>&1 || { \
		echo "error: cmarkgfm is not installed. Run 'poetry install --with doc-links' first." >&2; \
		exit 1; \
	}
	poetry run python scripts/check_doc_links.py

# Runs examples/payments with Docker Compose, checks the statuses, some headers, the replayed bodies and the charges of
# its demo (client.py --check), then removes its containers, network and volumes, whether the check passed or not. Needs
# Docker with Compose v2 and Python 3.11+ for client.py, not `make install`. If port 8000 is taken:
# APP_PORT=8001 make example
EXAMPLE_COMPOSE = docker compose -f examples/payments/compose.yaml
example:
	trap '$(EXAMPLE_COMPOSE) down -v' EXIT; trap 'exit 130' INT TERM; \
	$(EXAMPLE_COMPOSE) up --detach --build --wait || { $(EXAMPLE_COMPOSE) logs; exit 1; }; \
	python3 examples/payments/client.py --check || { $(EXAMPLE_COMPOSE) logs app; exit 1; }

build:
	poetry build

# Manual fallback only. Releases normally go through .github/workflows/release.yml: pushing a vX.Y.Z tag
# publishes to PyPI with Trusted Publishing (see CONTRIBUTING.md). This target needs a PyPI token configured
# for Poetry: poetry config pypi-token.pypi <token>
publish: build
	poetry publish

clean:
	rm -rf dist .pytest_cache .ruff_cache .coverage .coverage.* coverage.xml htmlcov
	find . -name '*.pyc' -exec rm -f {} +
	find . -name '__pycache__' -exec rm -rf {} +
