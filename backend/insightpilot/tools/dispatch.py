"""Allow-listed tool dispatch with evidence storage and limits (FR-A06). The model never chooses paths."""
from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Callable

import pandas as pd
from pydantic import ValidationError

from ..agent.budget import BudgetExceeded
from ..llm.adapter import LLMError
from ..retrieval.search import IndexUnavailable, SearchService
from .calc import calculate
from .docs import retrieve_docs
from .pandas_ops import MAX_INPUT_ROWS, apply_operations
from .schema import TOOL_INPUTS, ToolError, ToolResult
from .sql import SqlGuardError, list_tables, open_readonly, run_readonly, validate_sql

MAX_ROWS = 1000
MAX_EVIDENCE_BYTES = 1_000_000
PREVIEW_ROWS = 200
ALLOWED_TOOLS = set(TOOL_INPUTS)


def _jsonable(v):
    if isinstance(v, Decimal):
        return str(v)
    if isinstance(v, (bytes, bytearray)):
        return f"<{len(v)} bytes>"
    if isinstance(v, float) and v != v:
        return None
    return v


@dataclass
class ToolContext:
    run_id: str
    dataset_path: Path
    dataset_hash: str
    generation: int | None
    search: SearchService | None
    evidence_dir: Path
    sql_timeout: float = 5.0
    cancel_check: Callable[[], bool] | None = None


class EvidenceStore:
    def __init__(self, root: Path) -> None:
        self.root = root

    def _dir(self, run_id: str) -> Path:
        d = self.root / run_id
        d.mkdir(parents=True, exist_ok=True)
        return d

    @staticmethod
    def _safe(call_id: str) -> str:
        return re.sub(r"[^A-Za-z0-9_.-]", "_", call_id)

    def save_intent(self, run_id: str, call_id: str, intent: dict) -> None:
        p = self._dir(run_id) / f"{self._safe(call_id)}.intent.json"
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(intent, sort_keys=True, default=str), encoding="utf-8")
        tmp.replace(p)

    def load_intent(self, run_id: str, call_id: str) -> dict | None:
        p = self._dir(run_id) / f"{self._safe(call_id)}.intent.json"
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None

    def save_result(self, run_id: str, res: ToolResult) -> str:
        body = res.model_dump_json()
        h = hashlib.sha256(body.encode()).hexdigest()
        p = self._dir(run_id) / f"{self._safe(res.call_id)}.result.json"
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps({"sha256": h, "result": json.loads(body)}), encoding="utf-8")
        tmp.replace(p)
        return h

    def load_result(self, run_id: str, call_id: str) -> ToolResult | None:
        p = self._dir(run_id) / f"{self._safe(call_id)}.result.json"
        if not p.exists():
            return None
        d = json.loads(p.read_text(encoding="utf-8"))
        return ToolResult.model_validate(d["result"])


def inspect_schema(ctx: ToolContext, table: str | None, sample_count: int) -> dict:
    con = open_readonly(ctx.dataset_path)
    try:
        tables = list_tables(con)
        if table and table not in tables:
            raise SqlGuardError("unknown_table", f"no such table: {table}")
        out = []
        for t in ([table] if table else tables):
            name = t.replace('"', '""')
            cols = [{"name": c[1], "type": c[2]} for c in con.execute(f'PRAGMA table_info("{name}")')]
            n = con.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0]
            samples = []
            if sample_count:
                cur = con.execute(f'SELECT * FROM "{name}" LIMIT ?', (sample_count,))
                samples = [[(v[:500] if isinstance(v, str) else _jsonable(v)) for v in r] for r in cur.fetchall()]
            notes_flag = None
            out.append({"table": t, "columns": cols, "row_count": n, "samples": samples, "flag": notes_flag})
        return {"tables": out, "table_count": len(tables)}
    finally:
        con.close()


def run_tool(ctx: ToolContext, tool: str, args: dict, call_id: str, ledger=None, deadline: float | None = None) -> ToolResult:
    t0 = time.monotonic()

    def fail(code: str, msg: str, retryable: bool = False) -> ToolResult:
        return ToolResult(call_id=call_id, tool=tool, ok=False, error=ToolError(code=code, message=msg[:500], retryable=retryable),
                          latency_ms=int((time.monotonic() - t0) * 1000))

    if tool not in ALLOWED_TOOLS:
        return fail("guard_block", f"tool '{tool}' is not allow-listed")
    try:
        inp = TOOL_INPUTS[tool].model_validate(args)
    except ValidationError as e:
        return fail("invalid_args", "; ".join(f"{'.'.join(map(str, x['loc']))}: {x['msg']}" for x in e.errors()[:5]))
    try:
        if tool == "inspect_schema":
            payload = inspect_schema(ctx, inp.table, inp.sample_count)  # type: ignore[attr-defined]
        elif tool == "run_sql_readonly":
            r = run_readonly(ctx.dataset_path, inp.sql, inp.params, min(inp.row_limit, MAX_ROWS), ctx.sql_timeout,  # type: ignore[attr-defined]
                             cancel_check=ctx.cancel_check, deadline=deadline)
            payload = {"columns": r.columns, "rows": [[_jsonable(v) for v in row] for row in r.rows], "returned_count": r.returned_count,
                       "truncated": r.truncated, "exact_sql": r.exact_sql, "params": r.params}
        elif tool == "pandas_query":
            con = open_readonly(ctx.dataset_path)
            try:
                allowed = {t.lower() for t in list_tables(con)}
            finally:
                con.close()
            validate_sql(inp.source_sql, allowed)  # type: ignore[attr-defined]
            r = run_readonly(ctx.dataset_path, inp.source_sql, inp.params, MAX_INPUT_ROWS, ctx.sql_timeout, cancel_check=ctx.cancel_check, deadline=deadline)  # type: ignore[attr-defined]
            if r.truncated:
                return fail("too_large", f"pandas source exceeds {MAX_INPUT_ROWS} rows; aggregate in SQL first")
            df = pd.DataFrame(r.rows, columns=r.columns)
            df, log = apply_operations(df, inp)  # type: ignore[arg-type]
            truncated = len(df) > MAX_ROWS
            df = df.head(MAX_ROWS)
            payload = {"columns": [str(c) for c in df.columns], "rows": [[_jsonable(v.item() if hasattr(v, "item") else v) for v in row] for row in df.itertuples(index=False)],
                       "shape": [int(df.shape[0]), int(df.shape[1])], "truncated": truncated, "operation_log": log, "exact_sql": r.exact_sql,
                       "params": r.params, "operations": [o.model_dump() for o in inp.operations], "returned_count": int(df.shape[0])}  # type: ignore[attr-defined]
        elif tool == "calculate":
            payload = calculate(inp)  # type: ignore[arg-type]
        else:
            if ctx.search is None:
                return fail("unavailable", "knowledge base search unavailable")
            payload = retrieve_docs(ctx.search, inp, ctx.generation, ledger=ledger, deadline=deadline)  # type: ignore[arg-type]
    except SqlGuardError as e:
        return fail(e.code, e.message, retryable=e.code in ("unknown_column", "sql_error", "unknown_table", "sql_parse_error"))
    except BudgetExceeded:
        raise
    except LLMError as e:
        return fail(f"provider_{e.code}", e.message, e.retryable)
    except IndexUnavailable as e:
        return fail("index_unavailable", str(e))
    except (ValueError, KeyError, TypeError, ArithmeticError) as e:
        return fail("invalid_args", str(e) or e.__class__.__name__)
    size = len(json.dumps(payload, default=str))
    if size > MAX_EVIDENCE_BYTES:
        if "rows" in payload:
            while len(payload["rows"]) > 1 and len(json.dumps(payload, default=str)) > MAX_EVIDENCE_BYTES:
                payload["rows"] = payload["rows"][: len(payload["rows"]) // 2]
            if len(json.dumps(payload, default=str)) > MAX_EVIDENCE_BYTES:
                return fail("too_large", "a single result row exceeds 1 MB; select fewer or shorter columns")
            payload["truncated"] = True
            payload["returned_count"] = len(payload["rows"])
        else:
            return fail("too_large", "evidence exceeds 1 MB")
    eid = hashlib.sha256(f"{call_id}|{json.dumps(payload, sort_keys=True, default=str)}".encode()).hexdigest()[:16]
    return ToolResult(call_id=call_id, tool=tool, ok=True, payload=payload, evidence_id=eid, latency_ms=int((time.monotonic() - t0) * 1000))
