from abc import ABC, abstractmethod
from typing import Annotated, Any


class StorageBackend(ABC):
    """
    Abstract base class for implementing idempotency key storage.

    This interface defines the required methods for storing and retrieving
    cached responses and request locks used in idempotent API handling.

    Cached responses and locks live in separate namespaces: a lock on ``key``
    must never be readable or deletable through the cache methods, and vice versa.

    Locks are owned: ``acquire_lock`` stores the caller's ``token`` and
    ``release_lock`` / ``refresh_lock`` only act when the stored token matches,
    so a request whose lock expired can never release or extend a lock that
    another request acquired afterwards. ``commit_result`` acts then too, and also
    when nobody holds the lock and no response is stored, checked in one atomic
    step, so it never overwrites the response that another request stored.

    Report success only once the storage confirmed it: idemptx runs the endpoint, and
    ends the request, on what these methods return. ``True`` means that the storage said
    that it did what the method is for, and ``False``, or None from ``get``, that it said
    that it did not, or found nothing. When the storage fails, gives no answer, or gives
    one that it cannot have given to that call, raise: idemptx handles any exception as a
    storage failure, whose outcome is unknown. Never turn an answer that you did not
    check into a bool.
    """

    @abstractmethod
    def get(self, key: Annotated[str, 'The cache key to retrieve']) -> dict[str, Any] | None:
        """
        Retrieve a cached response by key.

        :param key: The cache key used for retrieval
        :return: A dictionary containing cached response data, or None if not found or expired
        """
        pass

    @abstractmethod
    def set(
        self,
        key: Annotated[str, 'The cache key to store under'],
        value: Annotated[dict[str, Any], 'The response payload to cache'],
        ttl: Annotated[float, 'Time-to-live for the cached value (in seconds)'],
    ) -> None:
        """
        Store a response value in the cache with expiration. Returns only once the storage confirmed it, else raises.

        :param key: The cache key to store the data under
        :param value: Dictionary with response data, status code, headers, etc.
        :param ttl: Time in seconds the value should remain in the cache
        """
        pass

    @abstractmethod
    def acquire_lock(
        self,
        key: Annotated[str, 'The cache key to lock'],
        ttl: Annotated[float, 'Expiration for the lock (in seconds)'],
        token: Annotated[str, 'Unique owner token of the caller'],
    ) -> bool:
        """
        Atomically acquire the lock for ``key`` if nobody holds it (or the holder's lock expired).

        If the lock is already held by ``token``, return True and leave its expiration unchanged: a client that
        retries a command whose reply was lost (e.g. redis-py with ``retry_on_timeout=True`` or ``retry=...``)
        finds the lock that its first attempt took. Only a caller that passes the same ``token`` gets this result,
        so every caller must use its own token. Errors of the backend propagate.

        :param key: The key to lock (same key as the cache entry it protects)
        :param ttl: Lock expiration time in seconds
        :param token: Unique token identifying the caller; required to release or refresh the lock
        :return: True if the lock is held by ``token`` (acquired now or already), False if another token holds it
        """
        pass

    @abstractmethod
    def release_lock(
        self,
        key: Annotated[str, 'The key whose lock to release'],
        token: Annotated[str, 'Owner token used to acquire the lock'],
    ) -> bool:
        """
        Release the lock for ``key`` only if it is still held by ``token`` (atomic compare-and-delete).

        :param key: The key to release the lock on
        :param token: The token passed to ``acquire_lock``
        :return: True if this call found the lock held by ``token`` and released it, False otherwise. False does
            not mean that another caller holds the lock: it may have expired, or an earlier attempt of the same
            release (a command retried after its reply was lost) may have released it already.
        """
        pass

    @abstractmethod
    def refresh_lock(
        self,
        key: Annotated[str, 'The key whose lock to extend'],
        ttl: Annotated[float, 'New expiration for the lock (in seconds)'],
        token: Annotated[str, 'Owner token used to acquire the lock'],
    ) -> bool:
        """
        Reset the lock's expiration to ``ttl`` seconds from now, only if it is still held by ``token``.

        :param key: The key whose lock to extend
        :param ttl: New lock expiration time in seconds
        :param token: The token passed to ``acquire_lock``
        :return: True if the lock is still held by ``token`` and was extended, False otherwise
        """
        pass

    @abstractmethod
    def commit_result(
        self,
        key: Annotated[str, 'The cache key to store under'],
        value: Annotated[dict[str, Any], 'The response payload to cache'],
        ttl: Annotated[float, 'Time-to-live for the cached value (in seconds)'],
        token: Annotated[str, 'Owner token used to acquire the lock'],
    ) -> bool:
        """
        Atomically store the response for ``key`` unless it would overwrite another request's work.

        Stores ``value`` and returns True when the lock on ``key`` is held by ``token`` (the lock is
        released in the same step), or when nobody holds the lock and no response is stored for ``key``
        (e.g. this request's lock expired). Only the current state is checked: once both have expired,
        nothing shows whether another request held the key in between. Otherwise another request holds
        the lock, or a response is already stored: nothing changes and it returns False.

        :param key: The cache key to store the data under
        :param value: Dictionary with response data, status code, headers, etc.
        :param ttl: Time in seconds the value should remain in the cache
        :param token: The token passed to ``acquire_lock``
        :return: True if this call stored ``value``, False if it changed nothing. False does not mean that
            another caller owns the key: an earlier attempt of the same commit (a command retried after its reply
            was lost) may have stored ``value`` and released the lock already.
        """
        pass


class AsyncStorageBackend(ABC):
    """
    Abstract base class for implementing asynchronous idempotency key storage.

    This interface defines async versions of the required methods for
    storing and retrieving cached responses and locks in idempotent API handling.
    See ``StorageBackend`` for the namespace and lock ownership contract, and for
    when to return a result and when to raise.
    """

    @abstractmethod
    async def get(self, key: Annotated[str, 'Cache key']) -> dict[str, Any] | None:
        """
        Asynchronously retrieve a cached response by key.

        :param key: The cache key used for retrieval
        :return: A dictionary containing cached response data, or None if not found or expired
        """
        pass

    @abstractmethod
    async def set(self, key: Annotated[str, 'Cache key'], value: dict[str, Any], ttl: float) -> None:
        """
        Asynchronously store a response in the cache with TTL. Returns only once the storage confirmed it, else raises.

        :param key: The cache key to store the data under
        :param value: Dictionary with response data, status code, headers, etc.
        :param ttl: Time in seconds the value should remain in the cache
        """
        pass

    @abstractmethod
    async def acquire_lock(self, key: Annotated[str, 'Lock key'], ttl: float, token: str) -> bool:
        """
        Atomically acquire the lock for ``key`` if nobody holds it (or the holder's lock expired).

        If the lock is already held by ``token``, return True and leave its expiration unchanged: a client that
        retries a command whose reply was lost (e.g. redis-py with ``retry_on_timeout=True`` or ``retry=...``)
        finds the lock that its first attempt took. Only a caller that passes the same ``token`` gets this result,
        so every caller must use its own token. Errors of the backend propagate.

        :param key: The key to lock (same key as the cache entry it protects)
        :param ttl: Lock expiration time in seconds
        :param token: Unique token identifying the caller; required to release or refresh the lock
        :return: True if the lock is held by ``token`` (acquired now or already), False if another token holds it
        """
        pass

    @abstractmethod
    async def release_lock(self, key: Annotated[str, 'Lock key'], token: str) -> bool:
        """
        Release the lock for ``key`` only if it is still held by ``token`` (atomic compare-and-delete).

        :param key: The key to release the lock on
        :param token: The token passed to ``acquire_lock``
        :return: True if this call found the lock held by ``token`` and released it, False otherwise. False does
            not mean that another caller holds the lock: it may have expired, or an earlier attempt of the same
            release (a command retried after its reply was lost) may have released it already.
        """
        pass

    @abstractmethod
    async def refresh_lock(self, key: Annotated[str, 'Lock key'], ttl: float, token: str) -> bool:
        """
        Reset the lock's expiration to ``ttl`` seconds from now, only if it is still held by ``token``.

        :param key: The key whose lock to extend
        :param ttl: New lock expiration time in seconds
        :param token: The token passed to ``acquire_lock``
        :return: True if the lock is still held by ``token`` and was extended, False otherwise
        """
        pass

    @abstractmethod
    async def commit_result(
        self, key: Annotated[str, 'Cache key'], value: dict[str, Any], ttl: float, token: str
    ) -> bool:
        """
        Atomically store the response for ``key`` unless it would overwrite another request's work.

        See ``StorageBackend.commit_result`` for the exact conditions.

        :param key: The cache key to store the data under
        :param value: Dictionary with response data, status code, headers, etc.
        :param ttl: Time in seconds the value should remain in the cache
        :param token: The token passed to ``acquire_lock``
        :return: True if this call stored ``value``, False if it changed nothing. False does not mean that
            another caller owns the key: an earlier attempt of the same commit (a command retried after its reply
            was lost) may have stored ``value`` and released the lock already.
        """
        pass
