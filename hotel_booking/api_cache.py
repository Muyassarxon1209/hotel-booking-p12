# hotel_booking/api_cache.py
"""The search cache (P08): copies of search answers for 30 seconds, in Redis. Nothing here must survive:
a cache that cannot be reached is skipped, never an error."""
from __future__ import annotations

import json
from typing import Protocol

from redis import Redis
from redis.exceptions import RedisError


class KeyValueStore(Protocol):
    def get(self, key: str) -> str | None: ...
    def set(self, key: str, value: str, ttl_seconds: int) -> None: ...
    def delete_prefix(self, prefix: str) -> None: ...


class InMemoryKeyValueStore:
    """A dictionary, for the tests. It never expires anything: a test clears it by invalidating."""

    def __init__(self) -> None:
        self._values: dict[str, str] = {}

    def get(self, key: str) -> str | None:
        return self._values.get(key)

    def set(self, key: str, value: str, ttl_seconds: int) -> None:
        self._values[key] = value

    def delete_prefix(self, prefix: str) -> None:
        for key in [key for key in self._values if key.startswith(prefix)]:
            del self._values[key]


class RedisKeyValueStore:
    def __init__(self, redis: Redis) -> None:
        self._redis = redis

    def get(self, key: str) -> str | None:
        return self._redis.get(key)

    def set(self, key: str, value: str, ttl_seconds: int) -> None:
        self._redis.set(key, value, ex=ttl_seconds)

    def delete_prefix(self, prefix: str) -> None:
        keys = list(self._redis.scan_iter(match=f"{prefix}*"))
        if keys:
            self._redis.delete(*keys)


class AvailabilityCache:
    """The free rooms of one stay, kept for ttl_seconds. Booking and cancelling clear all of them."""

    PREFIX = "availability:"

    def __init__(self, store: KeyValueStore, ttl_seconds: int = 30) -> None:
        self._store = store
        self._ttl = ttl_seconds

    def get(self, check_in: str, check_out: str) -> list[str] | None:
        try:
            text = self._store.get(f"{self.PREFIX}{check_in}:{check_out}")
        except RedisError:
            return None  # a cache that cannot answer is a miss
        return None if text is None else json.loads(text)

    def put(self, check_in: str, check_out: str, numbers: list[str]) -> None:
        try:
            self._store.set(f"{self.PREFIX}{check_in}:{check_out}", json.dumps(numbers), self._ttl)
        except RedisError:
            pass

    def invalidate(self) -> None:
        try:
            self._store.delete_prefix(self.PREFIX)
        except RedisError:
            print("Search cache: not cleared - a search can be up to 30 seconds old.", flush=True)
