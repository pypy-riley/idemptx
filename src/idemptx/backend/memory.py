import threading
import time
from typing import Annotated, Any

from .base import StorageBackend


class InMemoryBackend(StorageBackend):
    """
    In-memory implementation of the StorageBackend interface.

    This backend is useful for local development, testing, or single-instance deployments.
    It is not recommended for production use in distributed or multi-worker environments.

    Expiry uses ``time.monotonic()``, so wall-clock adjustments do not shorten or extend TTLs.
    Expired entries are dropped when they are read and, every ``sweep_interval`` seconds,
    by a full sweep triggered from any backend call, so memory does not grow without bound.
    """

    def __init__(self, sweep_interval: Annotated[float, 'Seconds between sweeps of expired entries'] = 60.0):
        if not sweep_interval > 0:
            raise ValueError('sweep_interval must be > 0')
        self._store: dict[str, tuple[float, dict[str, Any]]] = {}
        self._locks: dict[str, tuple[float, str]] = {}
        self._lock = threading.Lock()
        self._sweep_interval = sweep_interval
        self._next_sweep = self._now() + sweep_interval

    def _now(self) -> float:
        return time.monotonic()

    def _tick(self) -> float:
        """Return the current time and sweep expired entries if a sweep is due. Caller must hold self._lock."""
        now = self._now()
        if now >= self._next_sweep:
            self._store = {key: entry for key, entry in self._store.items() if entry[0] > now}
            self._locks = {key: entry for key, entry in self._locks.items() if entry[0] > now}
            self._next_sweep = now + self._sweep_interval
        return now

    def _live_lock(self, key: str, now: float) -> tuple[float, str] | None:
        """Return the unexpired lock entry for key, dropping it if expired. Caller must hold self._lock."""
        entry = self._locks.get(key)
        if entry is not None and entry[0] <= now:
            del self._locks[key]
            return None
        return entry

    def _live_entry(self, key: str, now: float) -> tuple[float, dict[str, Any]] | None:
        """Return the unexpired cache entry for key, dropping it if expired. Caller must hold self._lock."""
        entry = self._store.get(key)
        if entry is not None and entry[0] <= now:
            del self._store[key]
            return None
        return entry

    def get(self, key: Annotated[str, 'Cache key']) -> dict[str, Any] | None:
        with self._lock:
            entry = self._live_entry(key, self._tick())
            return None if entry is None else entry[1]

    def set(self, key: Annotated[str, 'Cache key'], value: dict[str, Any], ttl: float) -> None:
        with self._lock:
            now = self._tick()
            self._store[key] = (now + ttl, value)

    def acquire_lock(self, key: Annotated[str, 'Lock key'], ttl: float, token: str) -> bool:
        with self._lock:
            now = self._tick()
            entry = self._live_lock(key, now)
            if entry is not None:
                return entry[1] == token  # already ours: keep its expiry, like the Redis backends
            self._locks[key] = (now + ttl, token)
            return True

    def release_lock(self, key: Annotated[str, 'Lock key'], token: str) -> bool:
        with self._lock:
            now = self._tick()
            entry = self._live_lock(key, now)
            if entry is None or entry[1] != token:
                return False
            del self._locks[key]
            return True

    def refresh_lock(self, key: Annotated[str, 'Lock key'], ttl: float, token: str) -> bool:
        with self._lock:
            now = self._tick()
            entry = self._live_lock(key, now)
            if entry is None or entry[1] != token:
                return False
            self._locks[key] = (now + ttl, token)
            return True

    def commit_result(self, key: Annotated[str, 'Cache key'], value: dict[str, Any], ttl: float, token: str) -> bool:
        with self._lock:
            now = self._tick()
            lock = self._live_lock(key, now)
            if lock is None:
                if self._live_entry(key, now) is not None:
                    return False
            elif lock[1] != token:
                return False
            else:
                del self._locks[key]
            self._store[key] = (now + ttl, value)
            return True
