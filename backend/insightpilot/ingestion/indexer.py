"""Incremental / full re-index with staging generations and atomic pointer switch (FR-K04)."""
from __future__ import annotations

import json
import threading
import hashlib
import time
from pathlib import Path

from ..llm.adapter import LLMError
from ..persistence.db import Database, dumps, new_id, utcnow
from ..persistence.paths import safe_join
from ..retrieval.embed import EmbeddingService
from ..retrieval.search import VectorStore
from .loaders import LoadError, load_document
from .registry import content_hash, metadata_hash
from .splitter import CHUNK_SIZE, OVERLAP, split_document


class RegistryChanged(Exception):
    """The staging generation is stale. Re-read the registry before publishing."""


class BusyError(Exception):
    pass


class Indexer:
    def __init__(self, db: Database, root: Path, store: VectorStore, embeddings: EmbeddingService, events=None) -> None:
        self.db, self.root, self.store, self.embeddings, self.events = db, root, store, embeddings, events
        self._busy = threading.Lock()
        self.swap_lock = threading.RLock()  # Ask waits during exclusive swap

    @property
    def busy(self) -> bool:
        return self._busy.locked()

    def create_job(self, mode: str) -> str:
        jid = new_id()
        now = utcnow()
        with self.db.tx() as t:
            if self.busy or t.one("SELECT 1 FROM jobs WHERE kind='reindex' AND status IN ('queued','running')"):
                raise BusyError("a re-index job is already running")
            t.execute("INSERT INTO jobs(job_id,kind,status,progress_json,result_json,created_at,updated_at) VALUES (?,?,?,?,?,?,?)",
                      (jid, "reindex", "queued", dumps({"done": 0, "total": 0}), dumps({"mode": mode}), now, now))
        return jid

    def _job(self, jid: str, **kw) -> None:
        sets = {k: (dumps(v) if k.endswith("_json") else v) for k, v in kw.items()}
        sets["updated_at"] = utcnow()
        self.db.execute(f"UPDATE jobs SET {', '.join(f'{k}=?' for k in sets)} WHERE job_id=?", list(sets.values()) + [jid])

    def run_job(self, jid: str, mode: str) -> dict:
        if not self._busy.acquire(blocking=False):
            self._job(jid, status="failed", error="busy")
            raise BusyError("busy")
        t0 = time.monotonic()
        self._job(jid, status="running", started_at=utcnow())
        if self.events:
            self.events.emit(jid, "indexer", "job", f"reindex {mode} started", {"mode": mode})
        try:
            for attempt in range(3):
                try:
                    result = self._reindex(jid, mode)
                    break
                except RegistryChanged:
                    if attempt == 2:
                        raise
            result["duration_ms"] = int((time.monotonic() - t0) * 1000)
            self._job(jid, status="succeeded" if not result["errors"] else "succeeded_with_errors", result_json=result, ended_at=utcnow())
            self.db.execute("INSERT INTO index_jobs_log(job_id,summary_json,created_at) VALUES (?,?,?)", (jid, dumps(result), utcnow()))
            if self.events:
                self.events.emit(jid, "indexer", "job", "reindex finished", {k: v for k, v in result.items() if k != "errors"})
            return result
        except Exception as e:  # noqa: BLE001
            code = e.code if isinstance(e, LLMError) else "internal_error"
            msg = e.message if isinstance(e, LLMError) else f"{e.__class__.__name__}: {e}"
            self._job(jid, status="failed", error=msg, result_json={"mode": mode, "error_code": code, "duration_ms": int((time.monotonic() - t0) * 1000)},
                      ended_at=utcnow())
            if self.events:
                self.events.emit(jid, "indexer", "error", f"reindex failed: {code}", {"code": code})
            return {"error": msg}
        finally:
            self._busy.release()

    def _reindex(self, jid: str, mode: str) -> dict:
        cur_gen = self.db.get_meta("active_generation")
        cur_gen = int(cur_gen) if cur_gen else None
        fp_changed = self.db.get_meta("index_fingerprint") not in (None, self.embeddings.fingerprint())
        if fp_changed and mode != "full":
            raise ValueError("embedding model/dimension changed: a confirmed full rebuild is required")
        docs = self.db.all("SELECT * FROM documents WHERE status != 'removed' ORDER BY filename, doc_id")
        revisions = {d["doc_id"]: d["revision"] for d in docs}
        splitter = f"v1:{CHUNK_SIZE}:{OVERLAP}"
        reuse = mode == "incremental" and self.db.get_meta("splitter") == splitter and cur_gen is not None
        new_gen = max(self.db.scalar("SELECT MAX(generation) FROM chunks") or 0, cur_gen or 0) + 1
        counts = {"added": 0, "updated": 0, "removed": 0, "unchanged": 0, "errors": [], "mode": mode, "generation": new_gen}
        plan = []  # (doc, chunks, change)
        for d in docs:
            if d["status"] == "pending_removal":
                counts["removed"] += 1
                continue
            try:  # detect edits made directly on disk (the registry hash may be stale)
                disk = hashlib.sha256(safe_join(self.root, d["relpath"]).read_bytes()).hexdigest()
            except (OSError, ValueError):
                disk = None
            if disk and disk != d["source_hash"]:
                d = {**dict(d), "source_hash": disk}
            h = content_hash(d)
            unchanged = reuse and disk is not None and d["status"] == "indexed" and d["indexed_hash"] == h
            if unchanged:
                rows = self.db.all("SELECT * FROM chunks WHERE generation=? AND doc_id=? ORDER BY ordinal", (d["index_generation"], d["doc_id"]))
                if rows:
                    plan.append((d, rows, "unchanged"))
                    counts["unchanged"] += 1
                    continue
            try:
                secs = load_document(safe_join(self.root, d["relpath"]))
                chunks = split_document(d["doc_id"], secs)
                rows = [{"chunk_id": c.chunk_id, "ordinal": c.ordinal, "section": c.section, "page": c.page, "text": c.text,
                         "text_hash": c.text_hash} for c in chunks]
                change = "added" if d["index_generation"] is None else ("updated" if d["status"] != "indexed" or d["indexed_hash"] != h else "unchanged")
                plan.append((d, rows, change))
                counts[change] += 1
            except (LoadError, OSError, ValueError) as e:
                counts["errors"].append({"doc_id": d["doc_id"], "filename": d["filename"], "error": str(e)})
                if d["index_generation"] is not None and d["status"] != "pending_add":
                    rows = self.db.all("SELECT * FROM chunks WHERE generation=? AND doc_id=? ORDER BY ordinal", (d["index_generation"], d["doc_id"]))
                    if rows and d["status"] == "indexed":
                        plan.append((d, rows, "unchanged"))
        texts = [r["text"] for _, rows, _ in plan for r in rows]
        if (reuse and counts["unchanged"] == len(docs) and not counts["errors"]
                and self.db.get_meta("index_status") == "ok" and self.store.count(cur_gen) == len(texts)):
            with self.db.tx() as t:
                self._check_revisions(t, revisions)
            return {**counts, "generation": cur_gen, "chunks": len(texts), "skipped": True}
        self._job(jid, progress_json={"done": 0, "total": len(texts)})
        vecs = self.embeddings.embed_documents(texts, progress=lambda done, tot: self._job(jid, progress_json={"done": done, "total": tot}))
        coll = self.store.create(new_gen)
        try:
            ids, metas, embs, docs_txt = [], [], [], []
            chunk_rows = []
            i = 0
            for d, rows, _change in plan:
                for j, r in enumerate(rows):
                    meta = {"doc_id": d["doc_id"], "filename": d["filename"], "title": d["title"], "section": r["section"], "page": int(r["page"]),
                            "type": d["type"], "product": d["product"], "version": d["version"], "effective_date": d["effective_date"] or "",
                            "type_lc": d["type"].lower(), "product_lc": d["product"].lower(), "version_lc": d["version"].lower(),
                            "generation": new_gen, "source_hash": d["source_hash"]}
                    ids.append(r["chunk_id"])
                    metas.append(meta)
                    embs.append(vecs[i])
                    docs_txt.append(r["text"])
                    prev_id = rows[j - 1]["chunk_id"] if j > 0 else None
                    next_id = rows[j + 1]["chunk_id"] if j + 1 < len(rows) else None
                    chunk_rows.append((new_gen, r["chunk_id"], d["doc_id"], r["ordinal"], r["section"], r["page"], r["text"], r["text_hash"],
                                       prev_id, next_id, dumps({**meta, "overlap": OVERLAP, "chars": len(r["text"])})))
                    i += 1
            for b in range(0, len(ids), 500):
                coll.add(ids=ids[b:b + 500], embeddings=embs[b:b + 500], metadatas=metas[b:b + 500], documents=docs_txt[b:b + 500])
            if coll.count() != len(ids):
                raise RuntimeError("staging index count mismatch")
            now = utcnow()
            with self.swap_lock, self.db.tx() as t:
                self._check_revisions(t, revisions)
                t.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('splitter',?)", (splitter,))
                t.executemany("INSERT INTO chunks(generation,chunk_id,doc_id,ordinal,section,page,text,text_hash,prev_id,next_id,metadata_json) "
                              "VALUES (?,?,?,?,?,?,?,?,?,?,?)", chunk_rows)
                t.execute("UPDATE documents SET last_change=NULL WHERE status='indexed'")
                for d, rows, change in plan:
                    t.execute("UPDATE documents SET source_hash=?, indexed_hash=?, metadata_hash=?, index_generation=?, chunk_count=?, indexed_at=?, status='indexed', "
                              "last_change=?, error=NULL, updated_at=? WHERE doc_id=?",
                              (d["source_hash"], content_hash(d), metadata_hash(d), new_gen, len(rows), now if change != "unchanged" else (d["indexed_at"] or now),
                               change if change in ("added", "updated") else None, now, d["doc_id"]))
                for e in counts["errors"]:
                    t.execute("UPDATE documents SET status='error', error=?, updated_at=? WHERE doc_id=? AND status!='indexed'", (e["error"], now, e["doc_id"]))
                t.execute("UPDATE documents SET status='removed', deleted_at=?, chunk_count=0, last_change=NULL, updated_at=? WHERE status='pending_removal'", (now, now))
                t.execute("INSERT INTO meta(key,value) VALUES('active_generation',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (str(new_gen),))
                t.execute("INSERT INTO meta(key,value) VALUES('index_fingerprint',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (self.embeddings.fingerprint(),))
                t.execute("INSERT INTO meta(key,value) VALUES('index_status','ok') ON CONFLICT(key) DO UPDATE SET value=excluded.value")
                t.execute("INSERT INTO meta(key,value) VALUES('last_reindex',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                          (json.dumps({**{k: v for k, v in counts.items() if k != "errors"}, "error_count": len(counts["errors"]), "at": now, "job_id": jid}),))
        except Exception:
            self.store.drop(new_gen)
            raise
        # keep current and previous collections, plus any generation still pinned by a run that can retrieve again
        # (running, or interrupted and resumable); chunk rows stay as historical snapshots
        pinned = {int(r["g"]) for r in self.db.all(
            "SELECT DISTINCT index_generation AS g FROM runs WHERE index_generation IS NOT NULL "
            "AND (status IN ('Running','Stopping') OR (status='Stopped' AND stop_reason='interrupted'))")}
        for g in range(1, new_gen - 1):
            if g not in pinned:
                self.store.drop(g)
        counts["chunks"] = len(ids)
        return counts

    @staticmethod
    def _check_revisions(tx, revisions: dict) -> None:
        current = dict(tx.execute("SELECT doc_id,revision FROM documents WHERE status!='removed'"))
        if current != revisions:
            raise RegistryChanged("Documents changed during indexing. Retry when edits finish.")

    def verify_startup(self) -> str:
        gen = self.db.get_meta("active_generation")
        if not gen:
            self.db.set_meta("index_status", "empty")
            return "empty"
        expected = self.db.scalar("SELECT COUNT(*) FROM chunks WHERE generation=?", (int(gen),))
        status = "ok"
        if self.store.count(int(gen)) != expected:
            status = "degraded"
        if self.db.get_meta("index_fingerprint") != self.embeddings.fingerprint():
            status = "degraded"
        self.db.set_meta("index_status", status)
        return status
