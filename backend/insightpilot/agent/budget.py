"""Run ledger: conservative token reservation + reconciliation, call/step counters (FR-G02/03/07)."""
from __future__ import annotations

import threading
from dataclasses import dataclass, field, fields


class BudgetExceeded(Exception):
    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(detail or reason)
        self.reason = reason


@dataclass
class Ledger:
    budget: int
    max_model_calls: int = 15
    prompt_tokens: int = 0
    completion_tokens: int = 0
    thinking_tokens: int = 0
    embedding_input_tokens: int = 0
    estimated_tokens: int = 0       # charged from estimates (usage absent / unknown outcome)
    reserved_tokens: int = 0        # currently outstanding reservations
    model_calls: int = 0            # generation attempts incl. retries/repairs
    count_calls: int = 0            # count_tokens calls (not generation)
    embedding_calls: int = 0
    overrun: bool = False
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False, compare=False)

    @property
    def actual(self) -> int:
        return self.prompt_tokens + self.completion_tokens + self.thinking_tokens + self.embedding_input_tokens

    @property
    def committed(self) -> int:
        return self.actual + self.estimated_tokens

    @property
    def accounted(self) -> int:
        """Conservative combined meter: committed + outstanding reservations."""
        return self.committed + self.reserved_tokens

    def fraction(self) -> float:
        return self.accounted / self.budget if self.budget else 1.0

    def reserve(self, tokens: int, *, generation: bool = True) -> int:
        with self._lock:
            if generation and self.model_calls >= self.max_model_calls:
                raise BudgetExceeded("model_call_limit", "generation attempt limit reached")
            if self.committed + self.reserved_tokens + tokens > self.budget:
                raise BudgetExceeded("budget_exhausted", f"reservation {tokens} exceeds remaining budget")
            self.reserved_tokens += tokens
            if generation:
                self.model_calls += 1
            return tokens

    def reconcile(self, reservation: int, usage: dict | None) -> None:
        """Replace a reservation by actual usage; unknown outcome charges the full reservation (never refunded)."""
        with self._lock:
            self.reserved_tokens = max(0, self.reserved_tokens - reservation)
            if not usage or usage.get("estimated"):
                self.estimated_tokens += reservation
                return
            p, c, t = int(usage.get("prompt_tokens") or 0), int(usage.get("completion_tokens") or 0), int(usage.get("thinking_tokens") or 0)
            self.prompt_tokens += p
            self.completion_tokens += c
            self.thinking_tokens += t
            if p + c + t > reservation:
                self.overrun = True

    def reconcile_embedding(self, reservation: int, actual_tokens: int | None) -> None:
        with self._lock:
            self.reserved_tokens = max(0, self.reserved_tokens - reservation)
            self.embedding_calls += 1
            if actual_tokens is None:
                self.estimated_tokens += reservation
            else:
                self.embedding_input_tokens += actual_tokens

    def snapshot(self) -> dict:
        d = {f.name: getattr(self, f.name) for f in fields(self) if not f.name.startswith("_")}
        d.update(total_accounted=self.accounted, committed=self.committed, actual=self.actual,
                 estimate=self.estimated_tokens > 0 or self.reserved_tokens > 0)
        return d

    @classmethod
    def restore(cls, d: dict) -> "Ledger":
        keys = {"budget", "max_model_calls", "prompt_tokens", "completion_tokens", "thinking_tokens", "embedding_input_tokens",
                "estimated_tokens", "reserved_tokens", "model_calls", "count_calls", "embedding_calls", "overrun"}
        led = cls(**{k: d[k] for k in keys if k in d})
        # outstanding reservations at crash time are charged conservatively
        led.estimated_tokens += led.reserved_tokens
        led.reserved_tokens = 0
        return led


def estimate_tokens(text: str) -> int:
    return max(1, (len(text.encode("utf-8")) + 3) // 4)
