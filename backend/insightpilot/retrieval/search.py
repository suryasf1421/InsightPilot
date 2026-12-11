"""Chroma vector search over the active (or pinned) index generation (FR-K05)."""
from __future__ import annotations

import threading
from dataclasses import dataclass
from pathlib import Path

from ..agent.budget import Ledger
from ..persistence.db import Database
from .embed import EmbeddingService

FILTER_KEYS = ("type", "product", "version")


class IndexUnavailable(Exception):
    """The requested index generation has no vector collection (dropped or never built)."""


@dataclass
class Hit:
    chunk_id: str
    generation: int
    doc_id: str
    score: float
    meta: dict


class VectorStore:
    def __init__(self, path: Path) -> None:
        import chromadb
        from chromadb.config import Settings as CS

        path.mkdir(parents=True, exist_ok=True)
        self.client = chromadb.PersistentClient(path=str(path), settings=CS(anonymized_telemetry=False, allow_reset=False))
        self.lock = threading.RLock()

    @staticmethod
    def name(gen: int) -> str:
        return f"chunks_g{gen}"

    def create(self, gen: int):
        with self.lock:
            try:
                self.client.delete_collection(self.name(gen))
            except Exception:  # noqa: BLE001
                pass
            return self.client.create_collection(self.name(gen), metadata={"hnsw:space": "cosine"}, embedding_function=None)

    def get(self, gen: int):
        return self.client.get_collection(self.name(gen), embedding_function=None)

    def count(self, gen: int) -> int:
        try:
            return self.get(gen).count()
        except Exception:  # noqa: BLE001
            return -1

    def drop(self, gen: int) -> None:
        with self.lock:
            try:
                self.client.delete_collection(self.name(gen))
            except Exception:  # noqa: BLE001
                pass


class SearchService:
    def __init__(self, db: Database, store: VectorStore, embeddings: EmbeddingService) -> None:
        self.db, self.store, self.embeddings = db, store, embeddings

    def active_generation(self) -> int | None:
        v = self.db.get_meta("active_generation")
        return int(v) if v else None

    @staticmethod
    def canonical_filters(filters: dict | None) -> dict:
        out = {}
        for k in FILTER_KEYS:
            v = (filters or {}).get(k)
            if v is not None and str(v).strip():
                out[k] = str(v).strip().lower()
        return out

    def search(self, query: str, filters: dict | None = None, k: int = 5, generation: int | None = None,
               ledger: Ledger | None = None, deadline: float | None = None) -> tuple[list[Hit], dict]:
        gen = generation if generation is not None else self.active_generation()
        if gen is None:
            return [], {"generation": None, "reason": "no_index"}
        f = self.canonical_filters(filters)
        try:
            coll = self.store.get(gen)
        except Exception as e:  # noqa: BLE001
            raise IndexUnavailable(f"index generation {gen} is no longer available; re-index or start a new run") from e
        vec = self.embeddings.embed_query(query, ledger=ledger, deadline=deadline)
        total = coll.count()
        if total == 0:
            return [], {"generation": gen, "reason": "empty_index"}
        where = None
        conds = [{f"{key}_lc": val} for key, val in f.items()]
        if len(conds) == 1:
            where = conds[0]
        elif conds:
            where = {"$and": conds}
        n = min(total, k + 10)
        res = coll.query(query_embeddings=[vec], n_results=n, where=where, include=["metadatas", "distances"])
        hits = []
        for cid, dist, meta in zip(res["ids"][0], res["distances"][0], res["metadatas"][0]):
            hits.append(Hit(cid, gen, meta["doc_id"], round(1.0 - float(dist), 6), dict(meta)))
        hits.sort(key=lambda h: (-h.score, h.chunk_id))
        return hits[:k], {"generation": gen, "filters": f, "reason": None if hits else "filtered_out"}
