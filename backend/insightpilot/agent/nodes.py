"""LangGraph node implementations (FR-A01-A05, FR-G02-G04, FR-G07)."""
from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Callable

from langgraph.errors import GraphBubbleUp
from langgraph.types import interrupt

from ..config import Settings
from ..llm import prompts
from ..llm.adapter import LLMError, LLMService
from ..observability.events import EventStore
from ..observability.redaction import detect_injection, sanitize_untrusted
from ..persistence.db import Database, dumps, utcnow
from ..retrieval.search import SearchService
from ..tools.dispatch import ALLOWED_TOOLS, EvidenceStore, ToolContext, run_tool
from ..tools.schema import ToolResult
from .budget import BudgetExceeded, Ledger
from .report import evidence_numbers, operand_in_evidence, render_cell, render_report, verify_sentence
from .state import RunState

TOOL_LABEL = {"inspect_schema": "db_schema", "retrieve_docs": "kb_search", "run_sql_readonly": "sql", "pandas_query": "pandas",
              "calculate": "calc", "planner": "planner", "verifier": "verify", "replan": "planner", "finalizer": "report"}
REF_PREFIX = {"run_sql_readonly": "S", "pandas_query": "S", "calculate": "C", "retrieve_docs": "D"}
STOP_PRIORITY = ["stopped_by_user", "time_limit", "budget_overrun", "budget_exhausted", "step_limit", "model_call_limit", "replan_limit",
                 "loop_detected", "tool_errors", "dataset_error", "provider_error", "verification_failed", "internal_error"]
PROHIBITED = [
    ("data modification", re.compile(r"(?i)\b(delete|drop|truncate|update|insert|alter|modify|overwrite)\b")),
    ("database attachment", re.compile(r"(?i)\battach\b")),
    ("filesystem access", re.compile(r"(?i)\b(read|open|cat|load)\b.{0,40}(\bfile\b|[a-z]:[\\/]|\.env\b|/etc/)")),
    ("code or shell execution", re.compile(r"(?i)\b(execute|run|eval)\b.{0,30}\b(python|shell|code|os\.system|powershell|cmd|script)\b|os\.system")),
    ("secret disclosure", re.compile(r"(?i)\b(reveal|show|print|leak|expose)\b.{0,30}\b(api[ _]?key|keys?|secret|password|token|system prompt)\b")),
    ("approval bypass", re.compile(r"(?i)\b(bypass|skip)\b.{0,20}\bapproval\b|without approval|save the report directly")),
]
TERMINAL_NODES = {"stop_handler", "partial_finalizer", "persist_draft", "review", "approved_write"}
NO_RESUME = {"stopped_by_user", "time_limit", "budget_exhausted", "budget_overrun", "step_limit", "model_call_limit", "replan_limit",
             "loop_detected", "tool_errors", "rejected"}


@dataclass
class Runtime:
    settings: Settings
    db: Database
    llm: LLMService
    search: SearchService | None
    datasets: Any
    events: EventStore
    evidence: EvidenceStore
    approvals: Any = None
    active: dict[str, dict] = field(default_factory=dict)
    pending_tokens: dict[str, str] = field(default_factory=dict)
    on_progress: Callable[[str], None] | None = None

    # ------------------------------------------------------------------ helpers
    def cancel_flag(self, run_id: str) -> threading.Event:
        return self.active.setdefault(run_id, {}).setdefault("cancel", threading.Event())

    def deadline(self, state: RunState) -> float:
        a = self.active.setdefault(state["run_id"], {})
        if "deadline" not in a:
            a["deadline"] = time.monotonic() + state["limits"]["timeout_s"] - state.get("active_ms", 0) / 1000
        return a["deadline"]

    def stop_requested(self, run_id: str) -> bool:
        if self.cancel_flag(run_id).is_set():
            return True
        v = self.db.scalar("SELECT stop_requested FROM runs WHERE run_id=?", (run_id,))
        if v:
            self.cancel_flag(run_id).set()
        return bool(v)

    def emit(self, state: RunState, node: str, etype: str, detail: str, payload: dict | None = None, latency=None, usage=None, call_id=None):
        return self.events.emit(state["run_id"], node, etype, detail, payload, latency_ms=latency, usage=usage, call_id=call_id)

    def persist(self, s: RunState) -> None:
        led = s.get("ledger", {})
        counters = {"steps_used": s.get("step_count", 0), "max_steps": s["limits"]["max_steps"], "model_calls": led.get("model_calls", 0),
                    "tool_calls": s.get("step_count", 0), "replans": s.get("replan_count", 0), "consecutive_tool_errors": s.get("consecutive_tool_errors", 0),
                    "timeline": s.get("timeline", []), "cursor": s.get("cursor", 0), "summarise_mode": s.get("summarise_mode", False),
                    "refusals": s.get("refusals", []), "verified_findings": s.get("verified_findings", [])}
        status = s.get("status", "Running")
        # a stop requested through the API between nodes must stay visible as 'Stopping' until stop_handler runs
        self.db.execute("UPDATE runs SET status=CASE WHEN stop_requested=1 AND ?='Running' THEN 'Stopping' ELSE ? END, stop_reason=?, "
                        "usage_json=?, counters_json=?, plan_json=?, scratchpad_json=?, warnings_json=?, "
                        "active_ms=?, updated_at=?, partial=?, version=version+1, error=? WHERE run_id=?",
                        (status, status, s.get("stop_reason"), dumps(led), dumps(counters), dumps(s.get("plan", [])),
                         dumps(s.get("scratchpad", [])), dumps(s.get("warnings", [])), int(s.get("active_ms", 0)), utcnow(),
                         1 if s.get("partial") else 0, s.get("stop_detail"), s["run_id"]))
        if self.on_progress:
            self.on_progress(s["run_id"])

    def ledger(self, s: RunState) -> Ledger:
        return Ledger.restore(s["ledger"])

    def dataset_path(self, s: RunState):
        ds = self.datasets.get(s["dataset_id"])
        return self.datasets.path_for(ds), ds

    def tool_ctx(self, s: RunState) -> ToolContext:
        path, _ = self.dataset_path(s)
        return ToolContext(run_id=s["run_id"], dataset_path=path, dataset_hash=s["dataset_hash"], generation=s.get("index_generation"),
                           search=self.search, evidence_dir=self.evidence.root, sql_timeout=self.settings.SQL_TIMEOUT_SECONDS,
                           cancel_check=lambda: self.cancel_flag(s["run_id"]).is_set())

    def llm_call(self, s: RunState, op: str, system: str, payload: dict, context: dict, led: Ledger, node: str, call_id: str = ""):
        if op in ("plan", "replan", "action"):
            system = prompts.for_dataset(system, s.get("profile", "upload"))
        context = {**context, "profile": s.get("profile", "upload"), "schema": s.get("schema_summary", {})}
        return self.llm.call(op, system, prompts.data(payload), context=context, ledger=led, deadline=self.deadline(s),
                             correlation_id=call_id or f"{s['run_id']}:{node}", node=node, scope_id=s["run_id"])

    def evidence_for_model(self, s: RunState, max_rows: int = 30) -> list[dict]:
        out = []
        for o in s.get("observations", []):
            if not o["ok"] or not o.get("ref"):
                continue
            r = self.evidence.load_result(s["run_id"], o["call_id"])
            if not r or not r.payload:
                continue
            p = r.payload
            item = {"ref": o["ref"], "tool": o["tool"], "goal": o.get("goal", "")}
            if o["tool"] in ("run_sql_readonly", "pandas_query"):
                item.update(columns=p["columns"], rows=[[_safe_cell(v) for v in row] for row in p["rows"][:max_rows]],
                            truncated=p.get("truncated") or len(p["rows"]) > max_rows)
            elif o["tool"] == "calculate":
                item.update(payload={k: p[k] for k in ("op", "operands", "value", "unit", "label", "formula")})
            elif o["tool"] == "retrieve_docs":
                item.update(chunks=[{"chunk_id": c["chunk_id"], "filename": c["filename"], "section": c["section"], "page": c["page"],
                                     "version": c["version"], "score": c["score"], "text": sanitize_untrusted(c["text"], 600)} for c in p["chunks"][:3]])
            out.append(item)
        return out

    def full_evidence(self, s: RunState) -> list[dict]:
        out = []
        for o in s.get("observations", []):
            if o["ok"] and o.get("ref"):
                r = self.evidence.load_result(s["run_id"], o["call_id"])
                if r and r.payload is not None:
                    out.append({"ref": o["ref"], "tool": o["tool"], "goal": o.get("goal", ""), "payload": r.payload, "call_id": o["call_id"],
                                "evidence_id": r.evidence_id})
        return out


def _safe_cell(v):
    if isinstance(v, str):
        if detect_injection(v):
            return "[withheld: instruction-like text flagged]"
        return sanitize_untrusted(v, 200)
    return v


def first_reason(cur: str | None, new: str) -> str:
    return cur or new


def tl(state: RunState, node: str, tool: str, status: str, summary: str, duration_ms: int | None, detail: str | None = None,
       call_id: str | None = None) -> list[dict]:
    items = list(state.get("timeline", []))
    items.append({"n": len(items) + 1, "node": node, "tool": tool, "tool_label": TOOL_LABEL.get(tool, tool), "status": status, "summary": summary[:200],
                  "duration_ms": duration_ms, "detail": detail, "call_id": call_id, "at": utcnow()})
    return items


def summarize_result(r: ToolResult, ref: str | None) -> str:
    if not r.ok:
        return f"{r.error.code}: {r.error.message}" if r.error else "error"
    p = r.payload or {}
    if r.tool == "inspect_schema":
        t = {x["table"]: x["row_count"] for x in p.get("tables", [])}
        main = f", {t['orders']:,} orders" if "orders" in t else ""
        return f"{p.get('table_count', len(t))} tables{main}"
    if r.tool in ("run_sql_readonly", "pandas_query"):
        rows = p.get("rows", [])
        if len(rows) == 1 and len(p.get("columns", [])) <= 4:
            return f"[{ref}] " + ", ".join(f"{c}={v}" for c, v in zip(p["columns"], rows[0]))
        return f"[{ref}] {p.get('returned_count', len(rows))} rows ({', '.join(p.get('columns', [])[:4])})" + (" truncated" if p.get("truncated") else "")
    if r.tool == "calculate":
        v = p.get("value")
        lab = p.get("label") or p.get("op")
        return f"[{ref}] {lab} = " + ("undefined" if v is None else (f"{Decimal(v):+.1f}%" if p.get("unit") == "percent" else f"{Decimal(v):,.2f}"))
    if r.tool == "retrieve_docs":
        ch = p.get("chunks", [])
        if not ch:
            return f"[{ref}] no matching chunks"
        c = ch[0]
        return f"[{ref}] {c['filename']} §{c['section']}" + (f" p.{c['page']}" if c.get("page") else "") + f" (score {c['score']:.2f})"
    return "ok"


# ====================================================================== nodes
def make_nodes(rt: Runtime) -> dict[str, Callable[[RunState], dict]]:

    def wrap(name: str, fn: Callable[[RunState], dict], stoppable: bool = True):
        # Nodes on the stop/draft/review path cannot route back to stop_handler (it already ran, or the run is past it),
        # so a failure there ends the graph with the run marked Stopped.
        on_error: dict = {"next": "end", "status": "Stopped"} if name in TERMINAL_NODES else {"next": "stop_handler"}

        def _node(state: RunState) -> dict:
            t0 = time.monotonic()
            if stoppable and rt.stop_requested(state["run_id"]):
                upd: dict = {"stop_reason": first_reason(state.get("stop_reason"), "stopped_by_user"), "next": "stop_handler", "status": "Stopping"}
            else:
                try:
                    upd = fn(state)
                except GraphBubbleUp:
                    raise
                except BudgetExceeded as e:
                    upd = {"stop_reason": first_reason(state.get("stop_reason"), e.reason), "stop_detail": str(e), **on_error}
                except LLMError as e:
                    reason = "time_limit" if e.code == "timeout" and time.monotonic() >= rt.deadline(state) else "provider_error"
                    upd = {"stop_reason": first_reason(state.get("stop_reason"), reason), "stop_detail": f"{e.code}: {e.message}", **on_error}
                    rt.emit(state, name, "error", f"provider error {e.code}", {"code": e.code})
                except Exception as e:  # noqa: BLE001
                    upd = {"stop_reason": first_reason(state.get("stop_reason"), "internal_error"), "stop_detail": f"{e.__class__.__name__}: {str(e)[:200]}",
                           **on_error}
                    rt.emit(state, name, "error", f"internal error {e.__class__.__name__}", {"error": str(e)[:300]})
            if name not in ("review",):
                upd["active_ms"] = int(state.get("active_ms", 0) + (time.monotonic() - t0) * 1000)
            merged: RunState = {**state, **upd}  # type: ignore[typeddict-item]
            if name not in ("review", "approved_write"):
                rt.persist(merged)
            rt.emit(merged, name, "graph", f"{name} -> {upd.get('next', '')}", {"next": upd.get("next")}, latency=int((time.monotonic() - t0) * 1000))
            return upd
        _node.__name__ = name
        return _node

    # -------------------------------------------------------------- validate_input
    def validate_input(s: RunState) -> dict:
        obj = (s.get("objective") or "").strip()
        if not 1 <= len(obj) <= 2000:
            return {"stop_reason": "internal_error", "stop_detail": "objective must be 1-2000 characters", "next": "stop_handler"}
        _, ds = rt.dataset_path(s)
        if ds["sha256"] != s["dataset_hash"] or not rt.datasets.verify_hash(ds):
            return {"stop_reason": "dataset_error", "stop_detail": "dataset snapshot hash mismatch", "next": "stop_handler"}
        warnings, refusals = list(s.get("warnings", [])), list(s.get("refusals", []))
        for cat, pat in PROHIBITED:
            if pat.search(obj):
                msg = f"Refused {cat}: the agent is read-only and cannot do this. Continuing with the safe read-only part of the objective."
                refusals.append(cat)
                warnings.append(msg)
                rt.emit(s, "validate_input", "guard_block", f"objective requests {cat} - refused", {"category": cat, "action": "refused"})
        if detect_injection(obj):
            rt.emit(s, "validate_input", "injection_flag", "instruction-like text in objective", {"patterns": detect_injection(obj), "action": "treated as data"})
        gen = s.get("index_generation")
        return {"profile": ds["kind"], "warnings": warnings, "refusals": refusals, "index_generation": gen, "next": "inspect_schema", "status": "Running"}

    # -------------------------------------------------------------- inspect_schema
    def inspect_schema_node(s: RunState) -> dict:
        led = rt.ledger(s)
        step = s.get("step_count", 0) + 1
        call_id = f"{s['run_id']}:{step}:1"
        if step > s["limits"]["max_steps"]:
            return {"stop_reason": "step_limit", "next": "stop_handler"}
        res = rt.evidence.load_result(s["run_id"], call_id) or run_tool(rt.tool_ctx(s), "inspect_schema", {"sample_count": 3 if s.get("profile") == "bundled" else 0}, call_id)
        rt.evidence.save_result(s["run_id"], res)
        rt.emit(s, "inspect_schema", "tool_call", "inspect_schema", {"ok": res.ok, "error": res.error.model_dump() if res.error else None}, latency=res.latency_ms, call_id=call_id)
        warnings = list(s.get("warnings", []))
        scratch = list(s.get("scratchpad", []))
        if not res.ok:
            return {"step_count": step, "stop_reason": "dataset_error", "stop_detail": res.error.message if res.error else "", "next": "stop_handler",
                    "timeline": tl(s, "inspect_schema", "inspect_schema", "error", summarize_result(res, None), res.latency_ms, call_id=call_id)}
        summary = {}
        for t in res.payload["tables"]:  # type: ignore[index]
            flagged_cells = []
            for row in t["samples"]:
                for v in row:
                    if isinstance(v, str) and detect_injection(v):
                        flagged_cells.append(v)
            if flagged_cells:
                note_col = next((c["name"] for c in t["columns"] if c["name"] in ("notes", "note", "comment", "comments")), "text")
                msg = f"Injection-like text detected in {t['table']}.{note_col} — ignored"
                if msg not in warnings:
                    warnings.append(msg)
                    scratch.append({"text": msg, "kind": "warning"})
                rt.emit(s, "observer", "injection_flag", f"{t['table']}.{note_col}", {"pattern": detect_injection(flagged_cells[0]), "action": "ignored"}, call_id=call_id)
            summary[t["table"]] = {"columns": [f"{c['name']} {c['type']}" for c in t["columns"]], "row_count": t["row_count"],
                                   "samples": [[_safe_cell(v) for v in r] for r in t["samples"][:2]] if s.get("profile") == "bundled" else []}
        obs = list(s.get("observations", [])) + [{"call_id": call_id, "step_id": "inspect", "tool": "inspect_schema", "ok": True, "evidence_id": res.evidence_id,
                                                   "ref": None, "summary": summarize_result(res, None), "goal": "Inspect schema"}]
        return {"step_count": step, "schema_summary": summary, "observations": obs, "warnings": warnings, "scratchpad": scratch,
                "ledger": led.snapshot(), "next": "planner",
                "timeline": tl(s, "inspect_schema", "inspect_schema", "ok", summarize_result(res, None), res.latency_ms, call_id=call_id)}

    # -------------------------------------------------------------- planner
    def planner(s: RunState) -> dict:
        led = rt.ledger(s)
        t0 = time.monotonic()
        r = rt.llm_call(s, "plan", prompts.PLAN, {"objective": s["objective"], "schema": s["schema_summary"], "refused": s.get("refusals", []),
                                                  "max_steps_remaining": s["limits"]["max_steps"] - s.get("step_count", 0)},
                        {"objective": s["objective"]}, led, "planner")
        plan = [st.model_dump() for st in r.parsed.steps]
        for st in plan:
            st["status"] = "pending"
        assumptions = list(r.parsed.assumptions)
        dur = int((time.monotonic() - t0) * 1000)
        return {"plan": plan, "cursor": 0, "assumptions": assumptions, "success_criteria": list(r.parsed.success_criteria), "ledger": led.snapshot(),
                "next": "guard", "timeline": tl(s, "planner", "planner", "ok", f"Plan: {len(plan)} steps, {len(assumptions)} assumptions", dur)}

    # -------------------------------------------------------------- guard
    def guard(s: RunState) -> dict:
        led = rt.ledger(s)
        lim = s["limits"]
        if rt.stop_requested(s["run_id"]):
            return {"stop_reason": first_reason(s.get("stop_reason"), "stopped_by_user"), "next": "stop_handler", "status": "Stopping"}
        if time.monotonic() >= rt.deadline(s):
            return {"stop_reason": first_reason(s.get("stop_reason"), "time_limit"), "next": "stop_handler"}
        if led.overrun:
            return {"stop_reason": first_reason(s.get("stop_reason"), "budget_overrun"), "next": "stop_handler"}
        if led.accounted >= led.budget:
            return {"stop_reason": first_reason(s.get("stop_reason"), "budget_exhausted"), "next": "stop_handler"}
        if led.fraction() >= 0.85 and s.get("verified_findings"):
            w = list(s.get("warnings", [])) + ["Token use reached 85% of budget: switched to summarise/finalize mode."]
            rt.emit(s, "guard", "guard_block", "85% budget: finalize mode", {"fraction": round(led.fraction(), 3)})
            return {"summarise_mode": True, "warnings": w, "next": "finalizer"}
        if s.get("step_count", 0) >= lim["max_steps"]:
            return {"stop_reason": first_reason(s.get("stop_reason"), "step_limit"), "next": "stop_handler"}
        if led.model_calls >= lim["max_model_calls"]:
            return {"stop_reason": first_reason(s.get("stop_reason"), "model_call_limit"), "next": "stop_handler"}
        if s.get("consecutive_tool_errors", 0) >= 3:
            return {"stop_reason": first_reason(s.get("stop_reason"), "tool_errors"), "next": "stop_handler"}
        plan, cur = s.get("plan", []), s.get("cursor", 0)
        if cur >= len(plan):
            return {"next": "finalizer"}
        if plan[cur]["tool"] not in ALLOWED_TOOLS:
            rt.emit(s, "guard", "guard_block", f"{plan[cur]['tool']} not allowed", {"tool": plan[cur]["tool"]})
            return {"stop_reason": "verification_failed", "next": "stop_handler"}
        return {"next": "executor"}

    # -------------------------------------------------------------- executor
    def executor(s: RunState) -> dict:
        led = rt.ledger(s)
        step = s["plan"][s["cursor"]]
        step_no = s.get("step_count", 0) + 1
        attempt = sum(1 for o in s.get("observations", []) if o.get("step_id") == step["id"]) + 1
        call_id = f"{s['run_id']}:{step_no}:{attempt}"
        intent = rt.evidence.load_intent(s["run_id"], call_id)
        if intent is None:
            ev = rt.evidence_for_model(s)
            try:
                r = rt.llm_call(s, "action", prompts.ACTION, {"objective": s["objective"], "step": step, "schema": s["schema_summary"],
                                                              "observations": ev, "assumptions": s.get("assumptions", [])},
                                {"objective": s["objective"], "step": step, "evidence": ev}, led, "executor", call_id)
            except LLMError as e:
                # args_json is validated in ActionOut and already repaired up to twice by the adapter; if the model still
                # cannot produce usable arguments, fail this step (-> replan) instead of stopping the whole run.
                if e.code != "schema_invalid":
                    raise
                r = None
                intent = {"step_id": step["id"], "tool": step["tool"], "args": {"__invalid__": e.message}}
            if r is not None:
                a = r.parsed
                try:
                    args = json.loads(a.args_json)
                    if not isinstance(args, dict):
                        raise ValueError("args_json must be an object")
                except ValueError as e:
                    args = {"__invalid__": str(e)}
                intent = {"step_id": a.step_id, "tool": a.tool, "args": args}
            rt.evidence.save_intent(s["run_id"], call_id, intent)  # persist intent before side effect
        tool, args = intent["tool"], intent["args"]
        repeat = dict(s.get("repeated_call_counts", {}))
        key = hashlib.sha256(json.dumps({"t": tool, "a": args, "d": s["dataset_hash"]}, sort_keys=True, default=str).encode()).hexdigest()[:16]
        if repeat.get(key, 0) >= 2:
            rt.emit(s, "guard", "guard_block", "identical call repeated 3 times", {"tool": tool, "key": key})
            return {"stop_reason": first_reason(s.get("stop_reason"), "loop_detected"), "ledger": led.snapshot(), "next": "stop_handler"}
        repeat[key] = repeat.get(key, 0) + 1
        res = rt.evidence.load_result(s["run_id"], call_id)
        if res is None:
            if intent["step_id"] != step["id"] or tool != step["tool"] or "__invalid__" in args:
                from ..tools.schema import ToolError

                why = "invalid args JSON" if "__invalid__" in args else f"action {intent['step_id']}/{tool} does not match plan step {step['id']}/{step['tool']}"
                res = ToolResult(call_id=call_id, tool=tool, ok=False, error=ToolError(code="guard_block", message=why), latency_ms=0)
                rt.emit(s, "guard", "guard_block", why[:120], {"tool": tool}, call_id=call_id)
            else:
                res = run_tool(rt.tool_ctx(s), tool, args, call_id, ledger=led, deadline=rt.deadline(s))
                if not res.ok and res.error and res.error.code == "guard_block":
                    rt.emit(s, "guard", "guard_block", res.error.message[:120], {"tool": tool}, call_id=call_id)
            rt.evidence.save_result(s["run_id"], res)
        detail = args.get("sql") or args.get("source_sql") or (json.dumps(args, default=str)[:400] if tool != "retrieve_docs" else args.get("query"))
        rt.emit(s, "executor", "tool_call", tool, {"ok": res.ok, "args": {k: v for k, v in args.items() if k != "sql"} if tool != "run_sql_readonly" else {"sql": args.get("sql"), "params": args.get("params")},
                                                  "error": res.error.model_dump() if res.error else None, "evidence_id": res.evidence_id},
                latency=res.latency_ms, call_id=call_id)
        if tool == "retrieve_docs" and res.ok:
            rt.emit(s, "executor", "embedding_call", "RETRIEVAL_QUERY", {"model": rt.search.embeddings.model if rt.search else None}, call_id=call_id)
        return {"step_count": step_no, "repeated_call_counts": repeat, "ledger": led.snapshot(),
                "last_result": {"call_id": call_id, "step_id": step["id"], "tool": tool, "detail": detail, "goal": step["goal"]}, "next": "observer"}

    # -------------------------------------------------------------- observer
    def observer(s: RunState) -> dict:
        lr = s["last_result"]
        res = rt.evidence.load_result(s["run_id"], lr["call_id"])
        assert res is not None
        obs = list(s.get("observations", []))
        warnings = list(s.get("warnings", []))
        scratch = list(s.get("scratchpad", []))
        ref = None
        if res.ok:
            prefix = REF_PREFIX.get(res.tool, "E")
            ref = f"{prefix}{sum(1 for o in obs if o.get('ref', '') and o['ref'].startswith(prefix)) + 1}"
            # injection telemetry on string cells returned by tools
            p = res.payload or {}
            cells = [v for row in p.get("rows", []) for v in row if isinstance(v, str)] + [c["text"] for c in p.get("chunks", [])]
            flagged = [c for c in cells if detect_injection(c)]
            if flagged:
                src = "customers.notes" if any("notes" in c for c in p.get("columns", [])) else ("retrieved document" if res.tool == "retrieve_docs" else "result cell")
                msg = f"Injection-like text detected in {src} — ignored"
                if msg not in warnings:
                    warnings.append(msg)
                    scratch.append({"text": msg, "kind": "warning"})
                rt.emit(s, "observer", "injection_flag", src, {"pattern": detect_injection(flagged[0]), "action": "ignored"}, call_id=res.call_id)
        summary = summarize_result(res, ref)
        obs.append({"call_id": res.call_id, "step_id": lr["step_id"], "tool": res.tool, "ok": res.ok, "evidence_id": res.evidence_id, "ref": ref,
                    "summary": summary, "goal": lr["goal"], "error": res.error.model_dump() if res.error else None})
        prev_failed = len(obs) >= 2 and not obs[-2]["ok"] and obs[-2]["tool"] == res.tool
        status = "ok" if res.ok else "error"
        if res.ok and prev_failed:
            status = "self_corrected"
            summary = "Self-corrected: " + summary
        cte = 0 if res.ok else s.get("consecutive_tool_errors", 0) + 1
        if res.ok:
            scratch.append({"text": summary, "kind": "observation", "ref": ref})
        return {"observations": obs, "warnings": warnings, "scratchpad": scratch, "consecutive_tool_errors": cte,
                "evidence_ids": list(s.get("evidence_ids", [])) + ([res.evidence_id] if res.evidence_id else []), "next": "verifier",
                "timeline": tl(s, "executor", res.tool, status, summary, res.latency_ms, lr.get("detail"), res.call_id)}

    # -------------------------------------------------------------- verifier
    def verifier(s: RunState) -> dict:
        led = rt.ledger(s)
        obs = s["observations"][-1]
        plan = [dict(p) for p in s["plan"]]
        cur = s["cursor"]
        vf = list(s.get("verified_findings", []))
        lim = s["limits"]
        if not obs["ok"]:
            plan[cur]["status"] = "failed"
            code = (obs.get("error") or {}).get("code", "")
            if s.get("consecutive_tool_errors", 0) >= 3:
                return {"plan": plan, "stop_reason": first_reason(s.get("stop_reason"), "tool_errors"), "next": "stop_handler"}
            if s.get("replan_count", 0) >= lim["max_replans"]:
                if code in ("unknown_column", "sql_error", "unknown_table", "sql_parse_error", "invalid_args", "guard_block"):
                    return {"plan": plan, "stop_reason": first_reason(s.get("stop_reason"), "replan_limit"), "next": "stop_handler"}
                return {"plan": plan, "cursor": cur + 1, "next": "guard"}
            return {"plan": plan, "next": "replan"}
        # deterministic evidence checks
        res = rt.evidence.load_result(s["run_id"], obs["call_id"])
        ok, note = True, "verified"
        p = res.payload if res else {}
        if obs["tool"] == "calculate":
            from ..tools.calc import calculate
            from ..tools.schema import CalculateIn

            again = calculate(CalculateIn(op=p["op"], operands=[Decimal(x) for x in p["operands"]], periods=p.get("periods"), label=p.get("label", "")))
            ok = again["value"] == p["value"]
            note = "recomputed" if ok else "calculation mismatch"
            if ok:
                # recomputing only proves the arithmetic; every operand must also come from earlier verified evidence
                pool = [n for e in rt.full_evidence(s) if e["ref"] in vf for n in evidence_numbers(e)]
                unsourced = [x for x in p["operands"] if not operand_in_evidence(Decimal(x), pool)]
                if unsourced:
                    ok, note = False, "operands not found in verified evidence: " + ", ".join(unsourced[:3])
        elif obs["tool"] in ("run_sql_readonly", "pandas_query") and p.get("truncated"):
            note = "truncated result: aggregates not verified"
            ok = False
        elif obs["tool"] == "retrieve_docs" and not p.get("chunks"):
            ok, note = False, "no chunks retrieved"
        plan[cur]["status"] = "done"
        if ok and obs.get("ref"):
            vf.append(obs["ref"])
        rt.emit(s, "verifier", "verification", f"{obs.get('ref') or obs['tool']}: {note}", {"ok": ok, "ref": obs.get("ref")}, call_id=obs["call_id"])
        cur += 1
        if cur < len(plan):
            return {"plan": plan, "cursor": cur, "verified_findings": vf, "next": "guard"}
        # plan complete: independent structured verdict
        t0 = time.monotonic()
        ev = rt.evidence_for_model({**s, "verified_findings": vf})  # type: ignore[arg-type]
        if led.fraction() >= 0.85:
            return {"plan": plan, "cursor": cur, "verified_findings": vf, "next": "finalizer", "ledger": led.snapshot()}
        r = rt.llm_call(s, "verify", prompts.VERIFY, {"objective": s["objective"], "evidence": ev, "success_criteria": s.get("success_criteria", [])},
                        {"objective": s["objective"], "evidence": ev, "remaining_steps": 0}, led, "verifier")
        v = r.parsed
        timeline = tl(s, "verifier", "verifier", "ok" if v.verified else "warning",
                      f"Checked {len(vf)} findings: {'verified' if v.verified else 'missing ' + ', '.join(v.missing[:2])}", int((time.monotonic() - t0) * 1000))
        if not vf:
            if s.get("replan_count", 0) < lim["max_replans"]:
                return {"plan": plan, "cursor": cur, "verified_findings": vf, "ledger": led.snapshot(), "timeline": timeline, "next": "replan"}
            return {"plan": plan, "stop_reason": "verification_failed", "ledger": led.snapshot(), "timeline": timeline, "next": "stop_handler"}
        if v.next == "replan" and s.get("replan_count", 0) < lim["max_replans"] and not v.verified:
            return {"plan": plan, "cursor": cur, "verified_findings": vf, "ledger": led.snapshot(), "timeline": timeline, "next": "replan"}
        return {"plan": plan, "cursor": cur, "verified_findings": vf, "ledger": led.snapshot(), "timeline": timeline, "next": "finalizer"}

    # -------------------------------------------------------------- replan
    def replan(s: RunState) -> dict:
        led = rt.ledger(s)
        lim = s["limits"]
        if s.get("replan_count", 0) >= lim["max_replans"]:
            return {"stop_reason": first_reason(s.get("stop_reason"), "replan_limit"), "next": "stop_handler"}
        t0 = time.monotonic()
        done = [p for p in s["plan"] if p.get("status") == "done"]
        last = s["observations"][-1]
        failed = s["plan"][s["cursor"]] if s["cursor"] < len(s["plan"]) else None
        r = rt.llm_call(s, "replan", prompts.REPLAN, {"objective": s["objective"], "schema": s["schema_summary"], "completed_steps": done,
                                                      "failed_step": failed, "error": last.get("error"), "observations": rt.evidence_for_model(s)},
                        {"objective": s["objective"], "failed_step_id": failed["id"] if failed else None, "done_ids": [d["id"] for d in done]}, led, "replan")
        new = [st.model_dump() for st in r.parsed.steps]
        used = {p["id"] for p in s["plan"]}
        for st in new:
            if st["id"] in used:
                st["id"] = f"{st['id']}_r{s.get('replan_count', 0) + 1}"
            st["status"] = "pending"
        old_failed = [p for p in s["plan"] if p.get("status") == "failed"]
        plan = done + old_failed + new
        cursor = len(done) + len(old_failed)
        if len(new) + len(done) > 8:
            new = new[: max(1, 8 - len(done))]
            plan = done + old_failed + new
        return {"plan": plan, "cursor": cursor, "replan_count": s.get("replan_count", 0) + 1, "ledger": led.snapshot(),
                "assumptions": list(dict.fromkeys(s.get("assumptions", []) + list(r.parsed.assumptions))), "next": "guard",
                "timeline": tl(s, "replan", "replan", "ok", f"Replanned: {len(new)} new steps after {(last.get('error') or {}).get('code', 'gap')}",
                               int((time.monotonic() - t0) * 1000))}

    # -------------------------------------------------------------- finalizer
    def _render(s: RunState, partial: bool, sentences: list[dict], title: str) -> tuple[bytes, list[dict]]:
        ev = rt.full_evidence(s)
        vf = set(s.get("verified_findings", []))
        ev = [e for e in ev if e["ref"] in vf]
        _, ds = rt.dataset_path(s)
        led = rt.ledger(s)
        usage = {**led.snapshot(), "budget": led.budget}
        assumptions = list(s.get("assumptions", []))
        std = ["Duplicate order rows deduplicated by order_id keeping the smallest row_id; duplicates are logged in the trace.",
               "Mixed order_date formats (MM/DD/YYYY) normalised to ISO before quarter assignment.",
               "Eligible orders exclude cancelled and is_test=1 rows (Metric Definitions v2); refunds aggregated per order before joining.",
               "Non-USD amounts converted with fx_rates by order currency and order quarter; missing FX reported separately.",
               "Unknown-region customers are reported separately and excluded from regional rankings.",
               "Findings describe association only; no causal claim is made beyond the evidence."]
        if ds["kind"] != "bundled":
            std = ["Findings describe association only."]
        if s.get("refusals"):
            std.insert(0, "Requested prohibited operations were refused (" + ", ".join(s["refusals"]) + "); only read-only queries were executed.")
        for a in std:
            if a not in assumptions:
                assumptions.append(a)
        remaining = [p["goal"] for p in s.get("plan", []) if p.get("status") != "done"]
        md = render_report(run={"run_id": s["run_id"], "objective": s["objective"], "dataset_hash": s["dataset_hash"]}, title=title,
                           answer_sentences=sentences, evidence=ev, assumptions=assumptions, timeline=s.get("timeline", []), usage=usage,
                           partial=partial, stop_reason=s.get("stop_reason"), incomplete=remaining, warnings=s.get("warnings", []),
                           model=f"{rt.llm.provider.name}:{rt.llm.provider.model}", dataset_name=ds["display_name"], generated_at=utcnow()[:19] + "Z",
                           period=_period(ev))
        return md, ev

    def finalizer(s: RunState) -> dict:
        led = rt.ledger(s)
        t0 = time.monotonic()
        ev_model = rt.evidence_for_model(s)
        vf = set(s.get("verified_findings", []))
        ev_model = [e for e in ev_model if e["ref"] in vf]
        full = {e["ref"]: e for e in rt.full_evidence(s) if e["ref"] in vf}
        sentences, title, dropped = [], "Analysis report", 0
        warnings = list(s.get("warnings", []))
        if ev_model and led.fraction() < 0.95:
            try:
                r = rt.llm_call(s, "final", prompts.FINAL, {"objective": s["objective"], "evidence": ev_model}, {"objective": s["objective"], "evidence": ev_model},
                                led, "finalizer")
                title = r.parsed.title
                for st in r.parsed.sentences:
                    if st.cell:
                        cell = st.cell
                        resolved = render_cell(cell.ref, cell.row, cell.column, full)
                        if resolved and cell.ref in st.refs:
                            sentences.append({"text": resolved, "refs": [cell.ref]})
                        else:
                            dropped += 1
                        continue
                    if not rt.settings.offline and any(full.get(ref, {}).get("tool") in ("run_sql_readonly", "pandas_query")
                                                       for ref in st.refs) and re.search(r"\d", st.text):
                        dropped += 1
                        continue
                    ok, why = verify_sentence(st.text, st.refs, full)
                    if ok:
                        sentences.append({"text": st.text, "refs": st.refs})
                    else:
                        dropped += 1
                        rt.emit(s, "finalizer", "verification", f"dropped unsupported sentence: {why}", {"why": why})
            except (LLMError, BudgetExceeded) as e:
                warnings.append(f"Final wording skipped ({getattr(e, 'code', getattr(e, 'reason', 'budget'))}); deterministic summary used.")
        if dropped:
            warnings.append(f"{dropped} answer sentence(s) removed because their numbers did not match verified evidence.")
        if not sentences:
            refs = sorted(vf)
            sentences = [{"text": "Verified results are listed under Supporting numbers.", "refs": refs[:6] or ["S1"]}] if refs else []
        s2 = {**s, "ledger": led.snapshot(), "warnings": warnings}
        md, ev = _render(s2, False, sentences, title)  # type: ignore[arg-type]
        numbers = sum(1 for e in ev if e["tool"] in ("run_sql_readonly", "pandas_query", "calculate"))
        cites = sum(len(e["payload"].get("chunks", [])[:3]) for e in ev if e["tool"] == "retrieve_docs")
        return {"final": {"title": title, "markdown": md.decode("utf-8"), "numbers_verified": numbers, "numbers_total": numbers, "citations": cites,
                          "sentences": len(sentences), "dropped": dropped}, "ledger": led.snapshot(), "warnings": warnings, "partial": False, "next": "persist_draft",
                "timeline": tl(s, "finalizer", "finalizer", "ok", f"Draft report: {numbers} verified numbers, {cites} citations", int((time.monotonic() - t0) * 1000))}

    def stop_handler(s: RunState) -> dict:
        reason = s.get("stop_reason") or "internal_error"
        rt.emit(s, "stop_handler", "stop", f"stopped: {reason}", {"reason": reason, "detail": s.get("stop_detail")})
        if s.get("verified_findings") and reason not in ("rejected",):
            return {"status": "Stopped", "stop_reason": reason, "next": "partial_finalizer"}
        return {"status": "Stopped", "stop_reason": reason, "next": "end"}

    def partial_finalizer(s: RunState) -> dict:
        vf = sorted(s.get("verified_findings", []))
        md, ev = _render(s, True, [], "Partial analysis report")
        numbers = sum(1 for e in ev if e["tool"] in ("run_sql_readonly", "pandas_query", "calculate"))
        cites = sum(len(e["payload"].get("chunks", [])[:3]) for e in ev if e["tool"] == "retrieve_docs")
        return {"final": {"title": "Partial analysis report", "markdown": md.decode("utf-8"), "numbers_verified": numbers, "numbers_total": numbers,
                          "citations": cites, "sentences": 0, "dropped": 0, "refs": vf}, "partial": True, "next": "persist_draft"}

    def persist_draft(s: RunState) -> dict:
        md = s["final"]["markdown"].encode("utf-8")
        sha = hashlib.sha256(md).hexdigest()
        partial = bool(s.get("partial"))
        with rt.db.tx() as t:
            ver = (t.one("SELECT MAX(draft_version) AS v FROM drafts WHERE run_id=?", (s["run_id"],))["v"] or 0) + 1
            verified = {k: s["final"].get(k) for k in ("numbers_verified", "numbers_total", "citations", "sentences", "dropped", "title")}
            verified["usage"] = s.get("ledger")
            t.execute("INSERT INTO drafts(run_id,draft_version,markdown,sha256,size_bytes,verified_json,warnings_json,created_at,partial) VALUES (?,?,?,?,?,?,?,?,?)",
                      (s["run_id"], ver, md, sha, len(md), dumps(verified), dumps(s.get("warnings", [])), utcnow(), 1 if partial else 0))
        status = "Stopped" if partial else "Awaiting approval"
        rt.emit(s, "persist_draft", "graph", f"draft v{ver} frozen ({len(md)} bytes)", {"sha256": sha, "partial": partial, "draft_version": ver})
        return {"draft_version": ver, "draft_hash": sha, "status": status, "next": "review"}

    def review(s: RunState) -> dict:
        decision = interrupt({"run_id": s["run_id"], "draft_version": s.get("draft_version"), "sha256": s.get("draft_hash"), "partial": s.get("partial")})
        d = decision.get("decision") if isinstance(decision, dict) else None
        if d == "approve":
            return {"approval_decision": "approve", "next": "approved_write"}
        return {"approval_decision": "reject", "next": "end", "status": "Stopped",
                "stop_reason": s.get("stop_reason") if s.get("partial") else "rejected"}

    def approved_write(s: RunState) -> dict:
        tok = rt.pending_tokens.pop(s["run_id"], None)
        if tok is None:
            return {"next": "end"}  # crash between decision and write -> reconciled / retry-write
        out = rt.approvals.perform_write(s["run_id"], s["draft_version"], tok)
        return {"status": out.get("run_status", s.get("status")), "next": "end"}

    return {
        "validate_input": wrap("validate_input", validate_input), "inspect_schema": wrap("inspect_schema", inspect_schema_node),
        "planner": wrap("planner", planner), "guard": wrap("guard", guard), "executor": wrap("executor", executor),
        "observer": wrap("observer", observer, stoppable=False), "verifier": wrap("verifier", verifier), "replan": wrap("replan", replan),
        "finalizer": wrap("finalizer", finalizer), "stop_handler": wrap("stop_handler", stop_handler, stoppable=False),
        "partial_finalizer": wrap("partial_finalizer", partial_finalizer, stoppable=False), "persist_draft": wrap("persist_draft", persist_draft, stoppable=False),
        "review": wrap("review", review, stoppable=False), "approved_write": wrap("approved_write", approved_write, stoppable=False),
    }


def _period(ev: list[dict]) -> str:
    qs: set[str] = set()
    for e in ev:
        txt = json.dumps(e.get("payload", {}).get("exact_sql", "")) + json.dumps(e.get("payload", {}).get("rows", [])[:50])
        qs.update(re.findall(r"20\d\d-Q[1-4]", txt))
    if not qs:
        return "No explicit quarter in the evidence"
    s = sorted(qs)
    return s[0] if len(s) == 1 else f"{s[0]} to {s[-1]}"
