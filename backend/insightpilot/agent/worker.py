"""Single agent worker thread: start / stop / resume / startup recovery (SRS §2.3, FR-A04)."""
from __future__ import annotations

import json
import threading
from concurrent.futures import ThreadPoolExecutor

from langgraph.types import Command

from ..persistence.db import Database, dumps, new_id, utcnow
from .approvals import LATEST_DRAFT, REVIEWABLE
from .budget import Ledger
from .nodes import Runtime


class RunBusy(Exception):
    pass


class RunError(Exception):
    def __init__(self, code: str, message: str, status: int = 409) -> None:
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


class AgentWorker:
    def __init__(self, db: Database, rt: Runtime, graph, settings) -> None:
        self.db, self.rt, self.graph, self.settings = db, rt, graph, settings
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="agent")
        self._lock = threading.Lock()
        self.current: str | None = None
        self._pending: set[str] = set()
        self.exclusive = threading.Lock()  # evaluation vs agent mutual exclusion
        self.graph_lock = threading.RLock()

    @property
    def busy(self) -> bool:
        return self.current is not None or bool(self._pending)

    def _config(self, run_id: str) -> dict:
        return {"configurable": {"thread_id": run_id}, "recursion_limit": 250}

    def start(self, objective: str, dataset_id: str, token_budget: int, max_steps: int, request_id: str | None = None, wait: bool = False,
              request_hash: str | None = None) -> dict:
        objective = (objective or "").strip()
        if not 1 <= len(objective) <= 2000:
            raise RunError("VALIDATION_ERROR", "objective must be 1-2000 characters", 422)
        if not 1 <= token_budget <= self.settings.TOKEN_BUDGET:
            raise RunError("VALIDATION_ERROR", f"token_budget must be 1-{self.settings.TOKEN_BUDGET}", 422)
        if not 1 <= max_steps <= self.settings.MAX_STEPS:
            raise RunError("VALIDATION_ERROR", f"max_steps must be 1-{self.settings.MAX_STEPS}", 422)
        ds = self.rt.datasets.get(dataset_id)
        with self._lock:
            if request_id:
                prior = self.db.one("SELECT run_id, request_hash FROM runs WHERE request_id=?", (request_id,))
                if prior:
                    if request_hash and request_hash == prior["request_hash"]:
                        return self.summary(prior["run_id"])
                    raise RunError("IDEMPOTENCY_CONFLICT", "request_id was already used with a different payload")
            if self.exclusive.locked():
                raise RunBusy("an evaluation is running")
            run_id = new_id()
            limits = {"token_budget": token_budget, "max_steps": max_steps, "max_replans": self.settings.MAX_REPLANS,
                      "max_model_calls": self.settings.MAX_MODEL_CALLS, "timeout_s": self.settings.RUN_TIMEOUT_SECONDS}
            led = Ledger(budget=token_budget, max_model_calls=self.settings.MAX_MODEL_CALLS)
            now = utcnow()
            self.db.execute("INSERT INTO runs(run_id,objective,dataset_id,dataset_hash,status,limits_json,usage_json,"
                            "created_at,updated_at,request_id,request_hash,model) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                            (run_id, objective, dataset_id, ds["sha256"], "Queued", dumps(limits), dumps(led.snapshot()),
                             now, now, request_id, request_hash, f"{self.rt.llm.provider.name}:{self.rt.llm.provider.model}"))
            fut = self._submit(run_id)
        if wait:
            fut.result()
        return self.summary(run_id)

    def _submit(self, run_id: str):
        # Called under _lock so the FIFO executor sees the same order as the database.
        self._pending.add(run_id)
        return self.pool.submit(self._run_queued, run_id)

    def recover_queue(self) -> int:
        """Only the API process owns the queue. CLI evaluations must never drain it."""
        with self._lock:
            rows = self.db.all("SELECT run_id FROM runs WHERE status='Queued' ORDER BY created_at, rowid")
            for row in rows:
                if row["run_id"] not in self._pending:
                    self._submit(row["run_id"])
            return len(rows)

    def _run_queued(self, run_id: str) -> None:
        with self._lock:
            self._pending.discard(run_id)
            with self.db.tx() as t:
                row = t.one("SELECT * FROM runs WHERE run_id=? AND status='Queued'", (run_id,))
                if not row:
                    return  # cancelled before reaching the front of the queue
                model = f"{self.rt.llm.provider.name}:{self.rt.llm.provider.model}"
                if row["model"] != model:
                    t.execute("UPDATE runs SET status='Stopped',stop_reason='provider_error',error=?,updated_at=? WHERE run_id=?",
                              ("Model changed while queued. Start a new run.", utcnow(), run_id))
                    return
                gen = self.rt.search.active_generation() if self.rt.search else None
                t.execute("UPDATE runs SET status='Running',index_generation=?,updated_at=?,started_at=? WHERE run_id=?",
                          (gen, utcnow(), utcnow(), run_id))
            self.current = run_id
        state = {"run_id": run_id, "thread_id": run_id, "objective": row["objective"], "dataset_id": row["dataset_id"],
                 "dataset_hash": row["dataset_hash"], "index_generation": gen, "limits": json.loads(row["limits_json"]),
                 "ledger": json.loads(row["usage_json"]), "step_count": 0, "replan_count": 0, "consecutive_tool_errors": 0,
                 "active_ms": 0, "observations": [], "scratchpad": [], "warnings": [], "timeline": [], "status": "Running",
                 "stop_reason": None}
        self._execute(run_id, state, row["request_id"])

    def _execute(self, run_id: str, state_or_none, request_id: str | None = None) -> None:
        try:
            if state_or_none is not None:
                self.rt.events.emit(run_id, "worker", "graph", "run accepted", {"limits": state_or_none["limits"],
                                    "dataset": state_or_none["dataset_id"]}, request_id=request_id)
            self.graph.invoke(state_or_none, self._config(run_id))
        except Exception as e:  # noqa: BLE001
            self.db.execute("UPDATE runs SET status='Stopped', stop_reason=COALESCE(stop_reason,'internal_error'), error=?, updated_at=? WHERE run_id=?",
                            (f"{e.__class__.__name__}: {str(e)[:300]}", utcnow(), run_id))
            self.rt.events.emit(run_id, "worker", "error", f"worker crashed: {e.__class__.__name__}", {"error": str(e)[:300]})
        finally:
            r = self.db.one("SELECT status FROM runs WHERE run_id=?", (run_id,))
            if r and r["status"] in ("Running", "Stopping"):
                self.db.execute("UPDATE runs SET status='Stopped', stop_reason=COALESCE(stop_reason,'internal_error'), updated_at=? WHERE run_id=?", (utcnow(), run_id))
            self.rt.active.pop(run_id, None)
            with self._lock:
                if self.current == run_id:
                    self.current = None

    def stop(self, run_id: str) -> dict:
        with self._lock, self.db.tx() as t:
            r = t.one("SELECT status FROM runs WHERE run_id=?", (run_id,))
            if not r:
                raise RunError("NOT_FOUND", "run not found", 404)
            if r["status"] == "Queued":
                t.execute("UPDATE runs SET stop_requested=1,status='Stopped',stop_reason='stopped_by_user',updated_at=? "
                          "WHERE run_id=?", (utcnow(), run_id))
            elif r["status"] in ("Running", "Stopping"):
                t.execute("UPDATE runs SET stop_requested=1,status='Stopping',updated_at=? WHERE run_id=?", (utcnow(), run_id))
                self.rt.cancel_flag(run_id).set()
        if r["status"] in ("Queued", "Running", "Stopping"):
            self.rt.events.emit(run_id, "worker", "stop", "stop requested by user", {"reason": "stopped_by_user"})
        return self.summary(run_id)

    def resume(self, run_id: str, wait: bool = False) -> dict:
        r = self.db.one("SELECT * FROM runs WHERE run_id=?", (run_id,))
        if not r:
            raise RunError("NOT_FOUND", "run not found", 404)
        if r["status"] != "Stopped" or r["stop_reason"] != "interrupted":
            raise RunError("NOT_RESUMABLE", "only interrupted runs can resume; start a new run for limit or manual stops")
        ds = self.rt.datasets.get(r["dataset_id"])
        if ds["sha256"] != r["dataset_hash"] or not self.rt.datasets.verify_hash(ds):
            raise RunError("DATASET_CHANGED", "dataset snapshot hash changed; start a new run")
        if r["index_generation"] is not None and self.rt.search and self.rt.search.store.count(int(r["index_generation"])) < 0:
            raise RunError("INDEX_MISSING", "pinned index generation is no longer available; start a new run")
        usage = json.loads(r["usage_json"] or "{}")
        limits = json.loads(r["limits_json"])
        counters = json.loads(r["counters_json"] or "{}")
        if usage.get("total_accounted", 0) >= limits["token_budget"] or counters.get("steps_used", 0) >= limits["max_steps"] \
                or r["active_ms"] >= limits["timeout_s"] * 1000:
            raise RunError("LIMITS_EXHAUSTED", "no remaining budget/steps/time to resume")
        snap = self.graph.get_state(self._config(run_id))
        with self._lock:
            if self.busy or self.exclusive.locked():
                raise RunBusy("an analysis or evaluation is already running")
            self.current = run_id
        # restore status in checkpoint and DB; clear interrupted reason
        self.graph.update_state(self._config(run_id), {"status": "Running", "stop_reason": None})
        self.db.execute("UPDATE runs SET status='Running', stop_reason=NULL, stop_requested=0, updated_at=? WHERE run_id=?", (utcnow(), run_id))
        self.rt.events.emit(run_id, "worker", "graph", "explicit resume from checkpoint", {"checkpoint": (snap.config or {}).get("configurable", {}).get("checkpoint_id")})
        fut = self.pool.submit(self._execute, run_id, None)
        if wait:
            fut.result()
        return self.summary(run_id)

    def resume_review(self, run_id: str, decision: str, token: str | None):
        snap = self.graph.get_state(self._config(run_id))
        if not snap.next or "review" not in snap.next:
            return None
        if token:
            self.rt.pending_tokens[run_id] = token
        with self.graph_lock:
            return self.graph.invoke(Command(resume={"decision": decision}), self._config(run_id))

    def recover_startup(self) -> int:
        rows = self.db.all("SELECT run_id FROM runs WHERE status IN ('Running','Stopping')")
        for r in rows:
            self.db.execute("UPDATE runs SET status='Stopped', stop_reason='interrupted', updated_at=? WHERE run_id=?", (utcnow(), r["run_id"]))
            self.rt.events.emit(r["run_id"], "worker", "stop", "process restarted: run interrupted (explicit resume required)", {"reason": "interrupted"})
        return len(rows)

    # ------------------------------------------------------------------ views
    def summary(self, run_id: str) -> dict:
        r = self.db.one("SELECT r.*, d.display_name AS dataset_name FROM runs r JOIN datasets d ON d.dataset_id=r.dataset_id WHERE r.run_id=?", (run_id,))
        if not r:
            raise RunError("NOT_FOUND", "run not found", 404)
        appr = self.db.one("SELECT decision, approver, write_status, report_relpath, decided_at FROM approvals WHERE run_id=? ORDER BY draft_version DESC LIMIT 1", (run_id,))
        return self._summary(r, appr)

    @staticmethod
    def _summary(r: dict, appr: dict | None) -> dict:
        run_id = r["run_id"]
        usage = json.loads(r["usage_json"] or "{}")
        limits = json.loads(r["limits_json"])
        counters = json.loads(r["counters_json"] or "{}")
        elapsed = r["active_ms"]
        return {"run_id": run_id, "display_id": "r_" + run_id.replace("-", "")[:8], "objective": r["objective"], "dataset_id": r["dataset_id"],
                "dataset_name": r["dataset_name"], "dataset_hash": r["dataset_hash"], "index_generation": r["index_generation"], "status": r["status"],
                "stop_reason": r["stop_reason"], "elapsed_ms": elapsed, "steps_used": counters.get("steps_used", 0), "max_steps": limits["max_steps"],
                "model_calls": usage.get("model_calls", 0), "tool_calls": counters.get("tool_calls", 0), "usage": _usage_dto(usage, limits),
                "started_at": r["started_at"], "updated_at": r["updated_at"], "limits": limits, "partial": bool(r["partial"]),
                "approval": appr, "model": r["model"], "error": r["error"], "stop_requested": bool(r["stop_requested"])}

    def detail(self, run_id: str) -> dict:
        s = self.summary(run_id)
        r = self.db.one("SELECT * FROM runs WHERE run_id=?", (run_id,))
        counters = json.loads(r["counters_json"] or "{}")
        s.update(plan=json.loads(r["plan_json"]), scratchpad=json.loads(r["scratchpad_json"]), warnings=json.loads(r["warnings_json"]),
                 timeline=counters.get("timeline", []), counters=counters)
        d = self.db.one("SELECT draft_version, sha256, size_bytes, partial FROM drafts WHERE run_id=? ORDER BY draft_version DESC LIMIT 1", (run_id,))
        s["draft"] = d
        s["review_available"] = self.rt.approvals.review_available(r) if self.rt.approvals else False
        s["resumable"] = r["status"] == "Stopped" and r["stop_reason"] == "interrupted"
        s["report_available"] = bool(self.db.one("SELECT 1 FROM approvals WHERE run_id=? AND write_status='written'", (run_id,)))
        return s

    def list(self, status: str | None, search: str | None, offset: int, limit: int) -> dict:
        where, params = ["1=1"], []
        if status:
            st = {"queued": ("Queued",), "running": ("Running", "Stopping"), "awaiting approval": ("Awaiting approval",), "completed": ("Completed",), "stopped": ("Stopped",)}.get(status.lower(), (status,))
            where.append(f"status IN ({','.join('?' * len(st))})")
            params += list(st)
        if search:
            where.append("LOWER(objective) LIKE ?")
            params.append(f"%{search.lower()}%")
        w = " AND ".join(where)
        total = self.db.scalar(f"SELECT COUNT(*) FROM runs WHERE {w}", params)
        rows = self.db.all(f"""
            WITH page AS (
              SELECT run_id, dataset_id, dataset_hash, objective, index_generation, status,
                     stop_reason, active_ms, usage_json, limits_json, counters_json,
                     created_at, started_at, updated_at, partial, model, error, stop_requested
              FROM runs WHERE {w} ORDER BY created_at DESC, run_id DESC LIMIT ? OFFSET ?
            )
            SELECT r.*, d.display_name AS dataset_name, ({REVIEWABLE}) AS review_available,
                   a.decision, a.approver, a.write_status, a.report_relpath, a.decided_at
            FROM page r JOIN datasets d ON d.dataset_id=r.dataset_id
            {LATEST_DRAFT}
            LEFT JOIN approvals a ON a.run_id=r.run_id AND a.draft_version=(
                SELECT MAX(draft_version) FROM approvals WHERE run_id=r.run_id)
            ORDER BY r.created_at DESC, r.run_id DESC
        """, params + [limit, offset])
        counts = {x["status"]: x["n"] for x in self.db.all("SELECT status, COUNT(*) n FROM runs GROUP BY status")}
        items = []
        for row in rows:
            approval = {k: row[k] for k in ("decision", "approver", "write_status", "report_relpath", "decided_at")} if row["decision"] else None
            items.append({**self._summary(row, approval), "review_available": bool(row["review_available"])})
        return {"items": items, "total": total, "offset": offset, "limit": limit,
                "counts": {"all": sum(counts.values()), "queued": counts.get("Queued", 0), "running": counts.get("Running", 0) + counts.get("Stopping", 0),
                           "awaiting_approval": counts.get("Awaiting approval", 0), "completed": counts.get("Completed", 0), "stopped": counts.get("Stopped", 0)}}


def _usage_dto(u: dict, limits: dict) -> dict:
    return {"prompt_tokens": u.get("prompt_tokens", 0), "completion_tokens": u.get("completion_tokens", 0), "thinking_tokens": u.get("thinking_tokens", 0),
            "embedding_input_tokens": u.get("embedding_input_tokens", 0), "estimated_tokens": u.get("estimated_tokens", 0),
            "reserved_tokens": u.get("reserved_tokens", 0), "total_accounted": u.get("total_accounted", 0), "budget": limits["token_budget"],
            "estimate": bool(u.get("estimate")), "model_calls": u.get("model_calls", 0), "embedding_calls": u.get("embedding_calls", 0)}
