"""IDEMPTX_REQUIRE_REAL_REDIS makes a run without a reachable real Redis fail instead of quietly testing less."""

import pytest

from tests import conftest


@pytest.fixture
def unreachable_url(tmp_path):
    """A Redis URL that fails at once: a Unix socket that does not exist."""
    return f'unix://{tmp_path / "no-redis-here.sock"}'


def test_nothing_is_checked_unless_real_redis_is_required(monkeypatch, unreachable_url):
    monkeypatch.setattr(conftest, 'REQUIRE_REAL_REDIS', False)
    monkeypatch.setattr(conftest, 'REDIS_URL', unreachable_url)

    conftest.pytest_configure(None)


def test_requiring_real_redis_without_a_url_fails_the_run(monkeypatch):
    monkeypatch.setattr(conftest, 'REQUIRE_REAL_REDIS', True)
    monkeypatch.setattr(conftest, 'REDIS_URL', None)

    with pytest.raises(pytest.UsageError, match='IDEMPTX_TEST_REDIS_URL is not'):
        conftest.pytest_configure(None)


def test_requiring_real_redis_that_does_not_answer_fails_the_run(monkeypatch, unreachable_url):
    monkeypatch.setattr(conftest, 'REQUIRE_REAL_REDIS', True)
    monkeypatch.setattr(conftest, 'REDIS_URL', unreachable_url)

    with pytest.raises(pytest.UsageError, match='no Redis server answers'):
        conftest.pytest_configure(None)
