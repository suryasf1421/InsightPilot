"""Fast key/value cache for query embeddings and repeated Ask answers.

Uses Redis when REDIS_URL is set and reachable; otherwise falls back to a bounded in-process LRU so the app
never fails because the cache is down. Keys are namespaced and always include the embedding fingerprint or the
index generation, so a model change or re-index can never serve a stale vector or answer.
"""
from __future__ import annotations

import json
import logging
import threading
import time
from array import array
from collections import OrderedDict

log = logging.getLogger(__name__)


class _MemoryLRU:
    def __init__(self, max_items: int = 2000) -> None:
        self.max_items = max_items
        self._d: OrderedDict[str, tuple[float | None, bytes]] = OrderedDict()
        self._lock = threading.Lock()

    def get(self, key: str) -> bytes | None:
        with self._lock:
            item = self._d.get(key)
            if item is None:
                return None
            exp, val = item
            if exp is not None and exp < time.monotonic():
                del self._d[key]
                return None
            self._d.move_to_end(key)
            return val

    def set(self, key: str, val: bytes, ttl: int | None) -> None:
        with self._lock:
            self._d[key] = (time.monotonic() + ttl if ttl else None, val)
            self._d.move_to_end(key)
            while len(self._d) > self.max_items:
                self._d.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._d.clear()


class Cache:
    """`backend` is "redis" or "memory". Redis errors at runtime degrade to the memory cache, never to a request failure."""

    def __init__(self, redis_url: str = "", prefix: str = "insightpilot", answer_ttl: int = 86400, embedding_ttl: int = 7 * 86400) -> None:
        self.prefix = prefix
        self.answer_ttl, self.embedding_ttl = answer_ttl, embedding_ttl
        self.memory = _MemoryLRU()
        self.redis = None
        self.error: str | None = None
        self.hits = self.misses = 0
        if redis_url:
            try:
                import redis  # optional dependency

                client = redis.Redis.from_url(redis_url, socket_connect_timeout=0.5, socket_timeout=0.5)
                client.ping()
                self.redis = client
            except Exception as e:  # noqa: BLE001
                self.error = f"Redis unavailable ({e.__class__.__name__}); using in-memory cache."
                log.warning(self.error)

    @property
    def backend(self) -> str:
        return "redis" if self.redis is not None else "memory"

    def _k(self, ns: str, key: str) -> str:
        return f"{self.prefix}:{ns}:{key}"

    def _get(self, k: str) -> bytes | None:
        if self.redis is not None:
            try:
                v = self.redis.get(k)
                return v if v is None else bytes(v)
            except Exception as e:  # noqa: BLE001
                self.error = f"Redis error ({e.__class__.__name__}); using in-memory cache."
                self.redis = None
        return self.memory.get(k)

    def _set(self, k: str, v: bytes, ttl: int | None) -> None:
        if self.redis is not None:
            try:
                self.redis.set(k, v, ex=ttl)
                return
            except Exception as e:  # noqa: BLE001
                self.error = f"Redis error ({e.__class__.__name__}); using in-memory cache."
                self.redis = None
        self.memory.set(k, v, ttl)

    def _count(self, v) -> None:
        if v is None:
            self.misses += 1
        else:
            self.hits += 1

    # ---- typed helpers
    def get_vector(self, key: str) -> list[float] | None:
        raw = self._get(self._k("emb", key))
        self._count(raw)
        return list(array("f", raw)) if raw else None

    def set_vector(self, key: str, vec: list[float]) -> None:
        self._set(self._k("emb", key), array("f", vec).tobytes(), self.embedding_ttl)

    def get_json(self, ns: str, key: str):
        raw = self._get(self._k(ns, key))
        self._count(raw)
        return json.loads(raw) if raw else None

    def set_json(self, ns: str, key: str, obj, ttl: int | None = None) -> None:
        self._set(self._k(ns, key), json.dumps(obj, ensure_ascii=False, sort_keys=True).encode(), ttl or self.answer_ttl)

    def status(self) -> dict:
        return {"backend": self.backend, "hits": self.hits, "misses": self.misses, "error": self.error}
