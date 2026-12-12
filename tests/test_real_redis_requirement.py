"""IDEMPTX_REQUIRE_REAL_REDIS makes a run without a reachable real Redis fail instead of quietly testing less."""

import pytest
import redis

from tests import conftest

# Never connected to: the tests below replace Redis.ping, the only command the check sends.
REDIS_URL = 'redis://127.0.0.1:6379/0'


@pytest.fixture
def pings(monkeypatch):
    """Makes Redis.ping fail as if no server answered, without opening a socket; returns the clients pinged."""
    pinged = []

    def ping(self, **kwargs):
        pinged.append(self)
        raise redis.ConnectionError('Error 61 connecting to 127.0.0.1:6379. Connection refused.')

    monkeypatch.setattr(redis.Redis, 'ping', ping)
    return pinged


def test_nothing_is_checked_unless_real_redis_is_required(monkeypatch, pings):
    monkeypatch.setattr(conftest, 'REQUIRE_REAL_REDIS', False)
    monkeypatch.setattr(conftest, 'REDIS_URL', REDIS_URL)

    conftest.pytest_configure(None)

    assert pings == []


def test_requiring_real_redis_without_a_url_fails_the_run(monkeypatch, pings):
    monkeypatch.setattr(conftest, 'REQUIRE_REAL_REDIS', True)
    monkeypatch.setattr(conftest, 'REDIS_URL', None)

    with pytest.raises(pytest.UsageError, match='IDEMPTX_TEST_REDIS_URL is not'):
        conftest.pytest_configure(None)
    assert pings == []


def test_requiring_real_redis_that_does_not_answer_fails_the_run(monkeypatch, pings):
    monkeypatch.setattr(conftest, 'REQUIRE_REAL_REDIS', True)
    monkeypatch.setattr(conftest, 'REDIS_URL', REDIS_URL)

    with pytest.raises(pytest.UsageError, match='no Redis server answers at IDEMPTX_TEST_REDIS_URL: Error 61'):
        conftest.pytest_configure(None)
    assert len(pings) == 1
