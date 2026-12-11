"""Embedding service: Gemini contract (FR-K10) with cache, batching, validation, L2 normalisation."""
from __future__ import annotations

import hashlib
import math
import threading
import time
from array import array
from dataclasses import dataclass, field

from ..agent.budget import BudgetExceeded, Ledger
from ..llm.adapter import Embedder, LLMError
from ..persistence.db import Database, utcnow

NORMALIZATION_REVISION = "l2-v1"
RETRYABLE = {"rate_limited", "server", "timeout", "network"}


def l2(v: list[float]) -> list[float]:
    n = math.sqrt(sum(x * x for x in v))
    if not n or not math.isfinite(n):
        raise LLMError("server", "embedding vector has zero or non-finite norm")
    return [x / n for x in v]


@dataclass
class EmbedStats:
    requests: int = 0
    inputs: int = 0
    cache_hits: int = 0
    latency_ms: int = 0
    tokens: int = 0
    estimated_tokens: int = 0


@dataclass
class EmbeddingService:
    embedder: Embedder
    db: Database
    semaphore: threading.BoundedSemaphore
    batch_size: int = 16
    sleep: object = time.sleep
    stats: EmbedStats = field(default_factory=EmbedStats)
    cache: object = None  # insightpilot.cache.Cache: repeated query vectors are served from Redis / memory
    last_query_cached: bool = False

    @property
    def model(self) -> str:
        return self.embedder.model

    @property
    def dim(self) -> int:
        return self.embedder.dim

    def fingerprint(self) -> str:
        return f"{self.embedder.model}|{self.embedder.dim}|{NORMALIZATION_REVISION}|{'fake' if self.embedder.offline else 'live'}"

    def _key(self, text: str, task: str) -> str:
        return hashlib.sha256(f"{self.fingerprint()}|{task}|{text}".encode()).hexdigest()

    def _call(self, texts: list[str], task: str, deadline: float | None) -> tuple[list[list[float]], int | None]:
        retries = 0
        while True:
            t0 = time.monotonic()
            try:
                with self.semaphore:
                    vecs, toks = self.embedder.embed(texts, task)
                self.stats.requests += 1
                self.stats.inputs += len(texts)
                self.stats.latency_ms += int((time.monotonic() - t0) * 1000)
                if len(vecs) != len(texts):
                    raise LLMError("server", "embedding count mismatch")
                out = []
                for v in vecs:
                    if len(v) != self.dim or not all(math.isfinite(x) for x in v):
                        raise LLMError("server", "embedding has wrong dimension or non-finite values")
                    out.append(l2(v))
                return out, toks
            except LLMError as e:
                if e.code in RETRYABLE and retries < 2:
                    retries += 1
                    delay = max(2 ** (retries - 1), e.retry_after or 0)
                    if deadline is not None and time.monotonic() + delay >= deadline:
                        raise
                    self.sleep(delay)  # type: ignore[operator]
                    continue
                raise

    def embed_documents(self, texts: list[str], deadline: float | None = None, progress=None) -> list[list[float]]:
        """RETRIEVAL_DOCUMENT vectors, cached by SHA-256(normalized text + model + task + dim + revision)."""
        task = "RETRIEVAL_DOCUMENT"
        keys = [self._key(t, task) for t in texts]
        result: dict[int, list[float]] = {}
        cached = {}
        for i in range(0, len(keys), 500):
            part = keys[i:i + 500]
            for r in self.db.all(f"SELECT key, vector FROM emb_cache WHERE key IN ({','.join('?' * len(part))})", part):
                cached[r["key"]] = list(array("f", r["vector"]))
        todo = []
        for i, k in enumerate(keys):
            if k in cached:
                result[i] = cached[k]
                self.stats.cache_hits += 1
            else:
                todo.append(i)
        for b in range(0, len(todo), self.batch_size):
            idx = todo[b:b + self.batch_size]
            vecs, toks = self._call([texts[i] for i in idx], task, deadline)
            with self.db.tx() as t:
                for i, v in zip(idx, vecs):
                    t.execute("INSERT OR REPLACE INTO emb_cache(key,dim,vector,created_at) VALUES (?,?,?,?)",
                              (keys[i], self.dim, array("f", v).tobytes(), utcnow()))
                    result[i] = v
            if toks is not None:
                self.stats.tokens += toks
            else:
                self.stats.estimated_tokens += sum(max(32, len(texts[i].encode()) // 4) for i in idx)
            if progress:
                progress(len(result), len(texts))
        return [result[i] for i in range(len(texts))]

    def embed_query(self, text: str, ledger: Ledger | None = None, deadline: float | None = None) -> list[float]:
        key = self._key(text, "RETRIEVAL_QUERY")
        self.last_query_cached = False
        if self.cache is not None:
            hit = self.cache.get_vector(key)
            if hit is not None and len(hit) == self.dim:
                self.stats.cache_hits += 1
                self.last_query_cached = True
                return hit
        reservation = 0
        if ledger is not None:
            reservation = ledger.reserve(max(32, len(text.encode("utf-8"))), generation=False)
        try:
            vecs, toks = self._call([text], "RETRIEVAL_QUERY", deadline)
        except LLMError:
            if ledger is not None:
                ledger.reconcile_embedding(reservation, None)
            raise
        except BudgetExceeded:
            raise
        if ledger is not None:
            ledger.reconcile_embedding(reservation, toks)
        if toks is not None:
            self.stats.tokens += toks
        else:
            self.stats.estimated_tokens += max(32, len(text.encode()) // 4)
        if self.cache is not None:
            self.cache.set_vector(key, vecs[0])
        return vecs[0]
