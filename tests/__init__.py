import pytest

# Register these helpers before conftest.py or a test imports them so pytest can show the values in failed
# assertions and the checks still run under python -O.
pytest.register_assert_rewrite(
    'tests.coalescing_helpers',
    'tests.coalescing_redis_helpers',
    'tests.helpers',
    'tests.locking_helpers',
    'tests.loop_shutdown_helpers',
)
