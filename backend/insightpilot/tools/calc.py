"""Decimal calculator tool (FR-A06)."""
from __future__ import annotations

from decimal import Context, Decimal, InvalidOperation, localcontext

from .schema import CalculateIn

# Decimal contexts are thread-local, so a module-level getcontext().prec would only affect the importing thread;
# every calculation runs in its own context instead (the agent executes tools on a worker thread).
CALC_CONTEXT = Context(prec=34)
ARITY = {"change": 2, "share": 2, "difference": 2, "ratio": 2, "cagr": 2}


def calculate(inp: CalculateIn) -> dict:
    with localcontext(CALC_CONTEXT):
        return _calculate(inp)


def _calculate(inp: CalculateIn) -> dict:
    ops = inp.operands
    if inp.op in ARITY and len(ops) != ARITY[inp.op]:
        raise ValueError(f"{inp.op} requires exactly {ARITY[inp.op]} operands")
    if inp.op in ("sum", "mean") and len(ops) < 1:
        raise ValueError(f"{inp.op} requires at least one operand")
    value: Decimal | None = None
    reason = None
    unit = "number"
    if inp.op == "change":
        a, b = ops
        formula, unit = "(current - prior) / prior × 100", "percent"
        value = None if a == 0 else (b - a) / a * 100
        reason = "prior is zero; growth undefined" if a == 0 else None
    elif inp.op == "share":
        part, total = ops
        formula, unit = "part / total × 100", "percent"
        value = None if total == 0 else part / total * 100
        reason = "total is zero" if total == 0 else None
    elif inp.op == "difference":
        formula = "b - a"
        value = ops[1] - ops[0]
    elif inp.op == "ratio":
        formula = "a / b"
        value = None if ops[1] == 0 else ops[0] / ops[1]
        reason = "denominator is zero" if ops[1] == 0 else None
    elif inp.op == "cagr":
        if not inp.periods or inp.periods <= 0:
            raise ValueError("cagr requires positive periods")
        start, end = ops
        formula, unit = "(end / start)^(1/periods) - 1 × 100", "percent"
        if start <= 0 or end < 0:
            value, reason = None, "nonpositive CAGR base"
        else:
            try:
                value = ((end / start) ** (Decimal(1) / Decimal(inp.periods)) - 1) * 100
            except (InvalidOperation, OverflowError):
                value, reason = None, "CAGR undefined"
    elif inp.op == "sum":
        formula = "Σ operands"
        value = sum(ops, Decimal(0))
    else:
        formula = "Σ operands / n"
        value = sum(ops, Decimal(0)) / Decimal(len(ops))
    return {"op": inp.op, "operands": [str(o) for o in ops], "value": None if value is None else str(value.quantize(Decimal("0.000001"))),
            "formula": formula, "unit": unit, "reason": reason, "label": inp.label, "periods": inp.periods}
