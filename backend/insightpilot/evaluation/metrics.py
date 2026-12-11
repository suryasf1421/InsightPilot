"""Retrieval / grounding metric helpers (FR-E01)."""
from __future__ import annotations

import math


def first_rank(hits: list[dict], doc: str, section: str | None, page: int | None) -> int | None:
    for i, h in enumerate(hits, 1):
        if h["filename"] == doc and (section is None or h["section"] == section) and (page is None or h.get("page") == page):
            return i
    return None


def hit_rate(ranks: list[int | None], k: int) -> float:
    return sum(1 for r in ranks if r is not None and r <= k) / len(ranks) if ranks else 0.0


def mrr(ranks: list[int | None], k: int = 5) -> float:
    return sum((1.0 / r) if r is not None and r <= k else 0.0 for r in ranks) / len(ranks) if ranks else 0.0


def nearest_rank(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    v = sorted(values)
    idx = max(0, math.ceil(pct / 100 * len(v)) - 1)
    return round(v[idx], 1)


def status(value, target, op: str = ">=") -> str:
    if value is None:
        return "Not run"
    if target is None:
        return "Reported"
    ok = value >= target if op == ">=" else value <= target if op == "<=" else value == target
    return "Pass" if ok else "Fail"
