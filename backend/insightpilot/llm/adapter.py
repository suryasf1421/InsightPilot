"""Shared model protocol (FR-L01): one adapter for all generation; typed errors; bounded retries; ledger."""
from __future__ import annotations

import json
import random
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Protocol

from langchain_core.runnables import RunnableLambda
from pydantic import ValidationError

from ..agent.budget import BudgetExceeded, Ledger, estimate_tokens
from .schemas import DEFAULT_CAPS, SCHEMAS, gemini_json_schema

RETRYABLE = {"rate_limited", "server", "timeout", "network"}


class LLMError(Exception):
    """Typed provider/adapter error. `code` is one of: auth, invalid_model, quota, rate_limited, timeout, network,
    server, safety_blocked, context_too_long, config, schema_invalid, budget, unscripted, unavailable."""

    def __init__(self, code: str, message: str, retryable: bool = False, retry_after: float | None = None, http_status: int | None = None):
        super().__init__(message)
        self.code, self.message, self.retryable, self.retry_after, self.http_status = code, message, retryable, retry_after, http_status

    def to_dict(self) -> dict:
        return {"code": self.code, "message": self.message, "retryable": self.retryable}


@dataclass
class RawResult:
    text: str
    usage: dict
    finish_reason: str
    model: str


class Provider(Protocol):
    name: str
    model: str

    def generate(self, op: str, system: str, user: str, json_schema: dict, max_tokens: int, timeout: float, context: dict) -> RawResult: ...
    def count_tokens(self, system: str, user: str) -> int | None: ...


class Embedder(Protocol):
    model: str
    dim: int
    offline: bool

    def embed(self, texts: list[str], task: str) -> tuple[list[list[float]], int | None]: ...


@dataclass
class LLMResponse:
    parsed: Any
    model: str
    finish_reason: str
    usage: dict
    latency_ms: int
    request_id: str
    attempts: int
    repairs: int


@dataclass
class LLMService:
    provider: Provider
    semaphore: threading.BoundedSemaphore
    timeout: float = 120.0
    max_output_tokens: int = 2048
    on_event: Callable[..., None] | None = None
    sleep: Callable[[float], None] = time.sleep
    stats: dict = field(default_factory=lambda: {"calls": 0, "errors": 0, "first_pass_ok": 0, "repaired_ok": 0, "schema_failed": 0})

    def call(self, op: str, system: str, user: str, *, context: dict | None = None, ledger: Ledger | None = None,
             deadline: float | None = None, correlation_id: str = "", node: str = "", scope_id: str | None = None,
             max_repairs: int = 2) -> LLMResponse:
        schema_cls = SCHEMAS[op]
        cap = min(DEFAULT_CAPS.get(op, 2048), self.max_output_tokens)
        json_schema = gemini_json_schema(schema_cls)
        rid = str(uuid.uuid4())
        t0 = time.monotonic()
        attempts = repairs = 0
        usage_total = {"prompt_tokens": 0, "completion_tokens": 0, "thinking_tokens": 0, "total_tokens": 0, "estimated": False, "reservation": 0}
        cur_user = user
        transient_retries = 0
        while True:
            reservation = 0
            if ledger is not None:
                n = self.provider.count_tokens(system, cur_user + json.dumps(json_schema))
                if n is not None:
                    ledger.count_calls += 1
                est = n if n is not None else estimate_tokens(system + cur_user + json.dumps(json_schema))
                margin = max(256, est // 10)
                remaining = ledger.budget - ledger.accounted
                need_in = est + margin
                if need_in + 64 > remaining:
                    raise BudgetExceeded("budget_exhausted", "no generation fits in remaining budget")
                cap_eff = min(cap, remaining - need_in)
                reservation = ledger.reserve(need_in + cap_eff)
                cap_call = cap_eff
            else:
                cap_call = cap
            timeout = self.timeout
            if deadline is not None:
                timeout = min(timeout, max(1.0, deadline - time.monotonic()))
                if deadline - time.monotonic() <= 0:
                    if ledger is not None:
                        ledger.reconcile(reservation, {"prompt_tokens": 0, "completion_tokens": 0})
                    raise LLMError("timeout", "run deadline reached before model call")
            attempts += 1
            self.stats["calls"] += 1
            with self.semaphore:
                ts = time.monotonic()
                try:
                    raw = self.provider.generate(op, system, cur_user, json_schema, cap_call, timeout, context or {})
                except LLMError as e:
                    if ledger is not None:
                        ledger.reconcile(reservation, None)  # unknown outcome -> full charge
                    self.stats["errors"] += 1
                    self._emit(scope_id, node, op, attempts, int((time.monotonic() - ts) * 1000), None, error=e.code, call_id=correlation_id)
                    if e.code in RETRYABLE and transient_retries < 2:
                        transient_retries += 1
                        delay = (2 ** (transient_retries - 1)) + random.uniform(0, 0.25)
                        if e.retry_after:
                            delay = max(delay, e.retry_after)
                        if deadline is not None and time.monotonic() + delay >= deadline:
                            raise
                        self.sleep(delay)
                        continue
                    raise
            lat = int((time.monotonic() - ts) * 1000)
            u = dict(raw.usage)
            if ledger is not None:
                ledger.reconcile(reservation, u)
            for k in ("prompt_tokens", "completion_tokens", "thinking_tokens", "total_tokens"):
                usage_total[k] += int(u.get(k) or 0)
            usage_total["estimated"] = usage_total["estimated"] or bool(u.get("estimated"))
            usage_total["reservation"] += reservation
            self._emit(scope_id, node, op, attempts, lat, u, call_id=correlation_id)
            try:
                parsed = schema_cls.model_validate_json(raw.text)
                self.stats["first_pass_ok" if repairs == 0 else "repaired_ok"] += 1
                return LLMResponse(parsed, raw.model, raw.finish_reason, usage_total, int((time.monotonic() - t0) * 1000), rid, attempts, repairs)
            except ValidationError as ve:
                if repairs >= max_repairs:
                    self.stats["schema_failed"] += 1
                    raise LLMError("schema_invalid", f"{op} output failed schema validation after {repairs} repairs") from ve
                repairs += 1
                cur_user = (user + "\n\nYour previous output was invalid JSON for the schema. Errors: "
                            + "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in ve.errors()[:5])
                            + "\nReturn only a valid JSON object matching the schema.")

    def _emit(self, scope_id, node, op, attempt, latency, usage, error=None, call_id=None):
        if self.on_event and scope_id:
            detail = f"{op.upper()}" + (f" error={error}" if error else "")
            self.on_event(scope_id, node or op, "llm_call" if not error else "error", detail,
                          {"operation": op, "attempt": attempt, "model": getattr(self.provider, "model", ""), "error": error},
                          latency, usage, call_id)

    def runnable(self, op: str) -> RunnableLambda:
        """LangChain-compatible Runnable wrapper over the same adapter/budget (no second client)."""

        def _run(inp: dict) -> Any:
            return self.call(op, inp["system"], inp["user"], context=inp.get("context"), ledger=inp.get("ledger"),
                             deadline=inp.get("deadline"), correlation_id=inp.get("correlation_id", ""),
                             node=inp.get("node", ""), scope_id=inp.get("scope_id")).parsed

        return RunnableLambda(_run, name=f"gemini_{op}")
