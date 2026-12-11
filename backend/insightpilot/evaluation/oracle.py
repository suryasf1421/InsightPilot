"""Independent reference implementation of the canonical metric semantics (SRS §4.2).

This module is deliberately written with pandas + Decimal and shares no code with the
agent's SQL tools, so it can act as an oracle for fixture validation and agent evaluation.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

import pandas as pd

CENT = Decimal("0.01")


def q2(x: Decimal) -> Decimal:
    return x.quantize(CENT, rounding=ROUND_HALF_UP)


def norm_date(s: str) -> str | None:
    s = (s or "").strip()
    if len(s) == 10 and s[4] == "-" and s[7] == "-":
        return s
    if len(s) == 10 and s[2] == "/" and s[5] == "/":
        return f"{s[6:10]}-{s[0:2]}-{s[3:5]}"
    return None


def quarter_of(iso: str) -> str:
    return f"{iso[0:4]}-Q{(int(iso[5:7]) + 2) // 3}"


@dataclass
class Oracle:
    db_path: Path
    orders: pd.DataFrame = field(init=False)
    eligible: pd.DataFrame = field(init=False)
    duplicate_rows: int = field(init=False)
    invalid_dates: int = field(init=False)
    mixed_dates: int = field(init=False)

    def __post_init__(self) -> None:
        con = sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True)
        try:
            orders = pd.read_sql_query("SELECT * FROM orders ORDER BY row_id", con)
            customers = pd.read_sql_query("SELECT * FROM customers", con)
            products = pd.read_sql_query("SELECT * FROM products", con)
            refunds = pd.read_sql_query("SELECT * FROM refunds", con)
            fx = pd.read_sql_query("SELECT * FROM fx_rates", con)
        finally:
            con.close()
        self.raw_rows = len(orders)
        first = orders.groupby("order_id")["row_id"].transform("min")
        self.duplicate_rows = int((orders["row_id"] != first).sum())
        orders = orders[orders["row_id"] == first].copy()
        self.mixed_dates = int(orders["order_date"].str.contains("/").sum())
        orders["d"] = orders["order_date"].map(norm_date)
        self.invalid_dates = int(orders["d"].isna().sum())
        orders = orders[orders["d"].notna()].copy()
        orders["quarter"] = orders["d"].map(quarter_of)
        orders["month"] = orders["d"].str[0:7]
        orders = orders.merge(customers[["customer_id", "region_id", "segment"]], on="customer_id", how="left")
        orders = orders.merge(products[["product_id", "category"]], on="product_id", how="left")
        orders["region"] = orders["region_id"].fillna("UNKNOWN")
        self.fx = {(r.currency, r.quarter): Decimal(r.usd_per_unit) for r in fx.itertuples()}
        ref = refunds.groupby("order_id")["amount_minor"].sum()
        orders["refund_minor"] = orders["order_id"].map(ref).fillna(0).astype("int64")
        self.orders = orders
        el = orders[(orders["status"] == "completed") & (orders["is_test"] == 0)].copy()
        el["net_usd"] = [self._net(r) for r in el.itertuples()]
        el["gross_usd"] = [self._gross(r) for r in el.itertuples()]
        self.eligible = el
        self.refund_rows = len(refunds)
        self.null_region_customers = int(customers["region_id"].isna().sum())

    def _factor(self, r) -> Decimal:
        f = self.fx.get((r.currency, r.quarter))
        if f is None:
            raise ValueError(f"missing FX for {r.currency} {r.quarter}")
        return f

    def _gross(self, r) -> Decimal:
        g = Decimal(int(r.quantity) * int(r.unit_price_minor)) * (Decimal(10000 - int(r.discount_bps)) / Decimal(10000))
        return g / Decimal(100) * self._factor(r)

    def _net(self, r) -> Decimal:
        return self._gross(r) - Decimal(int(r.refund_minor)) / Decimal(100) * self._factor(r)

    # ---- metrics ---------------------------------------------------------
    def net_by(self, keys: list[str], df: pd.DataFrame | None = None) -> dict:
        df = self.eligible if df is None else df
        out: dict = {}
        for k, g in df.groupby(keys):
            out[k] = q2(sum(g["net_usd"], Decimal(0)))
        return out

    def net(self, **filters) -> Decimal:
        df = self.eligible
        for k, v in filters.items():
            df = df[df[k] == v]
        return q2(sum(df["net_usd"], Decimal(0)))

    def count(self, **filters) -> int:
        df = self.eligible
        for k, v in filters.items():
            df = df[df[k] == v]
        return int(len(df))

    def active_customers(self, region: str, quarter: str) -> int:
        df = self.eligible
        return int(df[(df["region"] == region) & (df["quarter"] == quarter)]["customer_id"].nunique())

    @staticmethod
    def growth(cur: Decimal, prior: Decimal) -> Decimal | None:
        if prior == 0:
            return None
        return (cur - prior) / prior * Decimal(100)

    def region_growth(self, cur_q: str, prior_q: str) -> dict[str, dict]:
        res = {}
        for reg in ["APAC", "EMEA", "NA", "LATAM", "ANZ"]:
            c, p = self.net(region=reg, quarter=cur_q), self.net(region=reg, quarter=prior_q)
            res[reg] = {"current": c, "prior": p, "growth_pct": self.growth(c, p)}
        return res

    def category_contribution(self, region: str, cur_q: str, prior_q: str) -> dict[str, Decimal | None]:
        df = self.eligible[self.eligible["region"] == region]
        total = self.net(region=region, quarter=cur_q) - self.net(region=region, quarter=prior_q)
        out = {}
        for cat in sorted(df["category"].unique()):
            d = df[df["category"] == cat]
            delta = q2(sum(d[d["quarter"] == cur_q]["net_usd"], Decimal(0))) - q2(sum(d[d["quarter"] == prior_q]["net_usd"], Decimal(0)))
            out[cat] = (delta / total * Decimal(100)) if total != 0 else None
        return out

    def channel_mix(self, region: str, quarter: str) -> dict[str, Decimal]:
        df = self.eligible[(self.eligible["region"] == region) & (self.eligible["quarter"] == quarter)]
        n = len(df)
        return {ch: Decimal(int((df["channel"] == ch).sum())) / Decimal(n) * 100 for ch in ["direct", "partner", "web"]} if n else {}

    def segment_share(self, year: str) -> dict[str, Decimal]:
        df = self.eligible[(self.eligible["quarter"].str.startswith(year)) & (self.eligible["region"] != "UNKNOWN")]
        total = sum(df["net_usd"], Decimal(0))
        return {s: sum(g["net_usd"], Decimal(0)) / total * 100 for s, g in df.groupby("segment")}

    def monthly_orders(self, year: str) -> dict[str, int]:
        df = self.eligible[self.eligible["month"].str.startswith(year)]
        return {m: int(len(g)) for m, g in df.groupby("month")}

    def avg_discount_bps(self, region: str, quarter: str) -> Decimal:
        df = self.eligible[(self.eligible["region"] == region) & (self.eligible["quarter"] == quarter)]
        return Decimal(int(df["discount_bps"].sum())) / Decimal(len(df)) if len(df) else Decimal(0)
