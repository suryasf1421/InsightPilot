"""Canonical append-only local event store + JSONL mirror (FR-O01)."""
from __future__ import annotations

import datetime as dt
import json
import threading
from pathlib import Path
from typing import Any

from ..persistence.db import Database, dumps, utcnow
from .redaction import scrub_obj

EVENT_TYPES = {"llm_call", "embedding_call", "tool_call", "guard_block", "injection_flag", "approval_decision", "error",
               "graph", "verification", "retrieval", "stop", "job", "write", "ask"}


class EventStore:
    def __init__(self, db: Database, traces_dir: Path, secrets: list[str] | None = None, langsmith: Any = None) -> None:
        self.db = db
        self.dir = traces_dir
        self.dir.mkdir(parents=True, exist_ok=True)
        self.secrets = [s for s in (secrets or []) if s]
        self._lock = threading.Lock()
        self.langsmith = langsmith

    def emit(self, scope_id: str, node: str, event_type: str, detail: str, payload: dict | None = None,
             latency_ms: int | None = None, usage: dict | None = None, call_id: str | None = None,
             request_id: str | None = None, started_at: str | None = None) -> dict:
        payload = scrub_obj(payload or {}, self.secrets)
        detail = scrub_obj(detail[:300], self.secrets)
        now = utcnow()
        with self._lock, self.db.tx() as t:
            row = t.one("SELECT COALESCE(MAX(seq),0) AS s, MIN(timestamp) AS t0 FROM events WHERE scope_id=?", (scope_id,))
            seq = int(row["s"]) + 1
            t0 = started_at or row["t0"] or now
            elapsed = int((_parse(now) - _parse(t0)).total_seconds() * 1000)
            t.execute("INSERT INTO events(scope_id,seq,timestamp,elapsed_ms,node,event_type,detail,payload_json,latency_ms,usage_json,call_id,request_id) "
                      "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                      (scope_id, seq, now, max(0, elapsed), node, event_type, detail, dumps(payload), latency_ms,
                       dumps(usage) if usage else None, call_id, request_id))
        ev = {"seq": seq, "timestamp": now, "elapsed_ms": max(0, elapsed), "run_id": scope_id, "request_id": request_id, "node": node,
              "event_type": event_type, "detail": detail, "payload": payload, "latency_ms": latency_ms, "usage": usage, "call_id": call_id}
        with open(self.dir / f"{scope_id}.jsonl", "a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(ev, sort_keys=True, ensure_ascii=False) + "\n")
        return ev

    def list(self, scope_id: str, event_type: str | None = None, search: str | None = None, offset: int = 0, limit: int = 100) -> dict:
        where, params = ["scope_id=?"], [scope_id]
        if event_type:
            types = [x for x in event_type.split(",") if x]
            where.append(f"event_type IN ({','.join('?' * len(types))})")
            params += types
        if search:
            where.append("(LOWER(detail) LIKE ? OR LOWER(node) LIKE ? OR LOWER(event_type) LIKE ? OR LOWER(payload_json) LIKE ?)")
            s = f"%{search.lower()}%"
            params += [s, s, s, s]
        w = " AND ".join(where)
        total = self.db.scalar(f"SELECT COUNT(*) FROM events WHERE {w}", params)
        rows = self.db.all(f"SELECT * FROM events WHERE {w} ORDER BY seq LIMIT ? OFFSET ?", params + [limit, offset])
        counts = {r["event_type"]: r["n"] for r in self.db.all("SELECT event_type, COUNT(*) n FROM events WHERE scope_id=? GROUP BY event_type", (scope_id,))}
        all_total = self.db.scalar("SELECT COUNT(*) FROM events WHERE scope_id=?", (scope_id,))
        span = self.db.scalar("SELECT MAX(elapsed_ms) FROM events WHERE scope_id=?", (scope_id,)) or 0
        ticks = [[r["seq"], r["elapsed_ms"], r["event_type"]] for r in self.db.all("SELECT seq, elapsed_ms, event_type FROM events WHERE scope_id=? ORDER BY seq", (scope_id,))]
        return {"items": [to_dto(r) for r in rows], "total": total, "offset": offset, "limit": limit,
                "counts": counts, "all_total": all_total, "span_ms": span, "ticks": ticks}

    def jsonl(self, scope_id: str) -> bytes:
        rows = self.db.all("SELECT * FROM events WHERE scope_id=? ORDER BY seq", (scope_id,))
        return "".join(json.dumps(to_dto(r), sort_keys=True, ensure_ascii=False) + "\n" for r in rows).encode("utf-8")


def to_dto(r: dict) -> dict:
    return {"seq": r["seq"], "timestamp": r["timestamp"], "elapsed_ms": r["elapsed_ms"], "run_id": r["scope_id"],
            "request_id": r["request_id"], "node": r["node"], "event_type": r["event_type"], "detail": r["detail"],
            "payload": json.loads(r["payload_json"]), "latency_ms": r["latency_ms"],
            "usage": json.loads(r["usage_json"]) if r["usage_json"] else None, "call_id": r["call_id"]}


def _parse(ts: str) -> dt.datetime:
    return dt.datetime.fromisoformat(ts.replace("Z", "+00:00"))
