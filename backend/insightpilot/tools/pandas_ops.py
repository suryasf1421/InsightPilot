"""Structured pandas operations over a guarded read-only SQL source (no eval/query strings)."""
from __future__ import annotations

import pandas as pd

from .schema import FilterOp, GroupByOp, HeadOp, PandasQueryIn, SelectOp, SortOp

MAX_INPUT_ROWS = 50_000
_FUNCS = {"sum", "count", "nunique", "mean", "min", "max"}


def apply_operations(df: pd.DataFrame, inp: PandasQueryIn) -> tuple[pd.DataFrame, list[str]]:
    log: list[str] = []
    for op in inp.operations:
        cols = set(df.columns)
        if isinstance(op, FilterOp):
            if op.column not in cols:
                raise ValueError(f"unknown column {op.column}")
            s = df[op.column]
            m = {"eq": lambda: s == op.value, "ne": lambda: s != op.value, "lt": lambda: s < op.value, "le": lambda: s <= op.value,
                 "gt": lambda: s > op.value, "ge": lambda: s >= op.value,
                 "in": lambda: s.isin(op.value if isinstance(op.value, list) else [op.value]), "is_null": lambda: s.isna()}[op.operator]()
            df = df[m]
            log.append(f"filter {op.column} {op.operator} {op.value!r} -> {len(df)} rows")
        elif isinstance(op, SelectOp):
            bad = [c for c in op.columns if c not in cols]
            if bad:
                raise ValueError(f"unknown columns {bad}")
            df = df[op.columns]
            log.append(f"select {op.columns}")
        elif isinstance(op, GroupByOp):
            bad = [c for c in op.columns if c not in cols] + [a.column for a in op.aggregates if a.column not in cols]
            if bad:
                raise ValueError(f"unknown columns {bad}")
            aliases = [a.alias for a in op.aggregates]
            if len(set(aliases)) != len(aliases):
                raise ValueError("duplicate aggregate alias")
            spec = {a.alias: pd.NamedAgg(column=a.column, aggfunc=a.func) for a in op.aggregates if a.func in _FUNCS}
            df = df.groupby(op.columns, dropna=False).agg(**spec).reset_index()
            log.append(f"groupby {op.columns} {[(a.column, a.func, a.alias) for a in op.aggregates]}")
        elif isinstance(op, SortOp):
            if op.column not in cols:
                raise ValueError(f"unknown column {op.column}")
            df = df.sort_values(op.column, ascending=op.ascending, kind="mergesort")
            log.append(f"sort {op.column} {'asc' if op.ascending else 'desc'}")
        elif isinstance(op, HeadOp):
            df = df.head(op.n)
            log.append(f"head {op.n}")
    return df, log
