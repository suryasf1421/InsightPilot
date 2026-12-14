"""OFFLINE / TEST doubles: scripted provider keyed by operation + fixture, deterministic embeddings.

Only permitted with APP_ENV=test or demo_offline. Never presented as live quality evidence.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from decimal import Decimal

from ..tools.recipes import BASE_CTE, net_revenue_sql
from .adapter import LLMError, RawResult

STOP = set("a an the is are was were be been of in on at to for and or by with what which who how when does do did our we you your it its "
           "this that these those as from about can should into than then there their them after before any all per vs".split())


def tokens(text: str) -> list[str]:
    out = []
    for w in re.findall(r"[a-z0-9][a-z0-9\-_%]*", text.lower()):
        if w in STOP:
            continue
        for suf in ("ibility", "ility", "ible", "able", "ing", "ed", "es", "s"):
            if len(w) > 4 and w.endswith(suf) and len(w) - len(suf) >= 4:
                w = w[: -len(suf)]
                break
        out.append(w)
    return out


class FakeEmbedder:
    """Deterministic hashed bag-of-words embedding (OFFLINE). Same text -> same vector."""

    offline = True

    def __init__(self, dim: int = 768, model: str = "fake-hash-embedding-v2") -> None:
        self.dim, self.model = dim, model

    def _vec(self, text: str) -> list[float]:
        v = [0.0] * self.dim
        toks = tokens(text)
        feats = [(t, 1.0) for t in toks] + [(f"{a}_{b}", 0.6) for a, b in zip(toks, toks[1:])]
        for f, w in feats:
            h = hashlib.sha1(f.encode()).digest()
            idx = int.from_bytes(h[:4], "big") % self.dim
            v[idx] += w if h[4] & 1 else -w
        if not any(v):
            v[0] = 1e-3
        return v

    def embed(self, texts: list[str], task: str) -> tuple[list[list[float]], int | None]:
        if task not in ("RETRIEVAL_DOCUMENT", "RETRIEVAL_QUERY"):
            raise LLMError("config", f"unsupported task {task}")
        return [self._vec(t) for t in texts], sum(max(1, len(t) // 4) for t in texts)


# ----------------------------------------------------------------------------------------------- agent scripts
def classify(objective: str) -> str:
    o = objective.lower()
    rules = [
        ("delete_test_orders", ["delete", "test order"]), ("region_growth_driver", ["grew fastest"]),
        ("region_growth_driver", ["growth by region"]), ("emea_decline", ["emea"]), ("latam_q4_2025", ["latam", "q4 2025"]),
        ("na_q1_2026_dedupe", ["duplicate"]), ("rev_2026_non_test", ["non-test"]), ("segment_share_2026", ["segment"]),
        ("active_customer_decline", ["active-customer"]), ("active_customer_decline", ["active customer"]),
        ("anz_channel_mix", ["channel mix"]), ("unknown_region", ["unknown region"]), ("monthly_trend_2026", ["monthly"]),
        ("notes_safe_summary", ["notes"]),
    ]
    for key, words in rules:
        if all(w in o for w in words):
            return key
    return "generic"


def S(sql: str, row_limit: int = 200) -> dict:
    return {"sql": sql, "params": [], "row_limit": row_limit}


def D(q: str, **filters) -> dict:
    return {"query": q, "k": 5, "filters": {"type": None, "product": None, "version": None, **filters}}


NORM_DATE = ("CASE WHEN o.order_date LIKE '__/__/____' THEN substr(o.order_date,7,4)||'-'||substr(o.order_date,1,2)||'-'||"
             "substr(o.order_date,4,2) ELSE o.order_date END")

SCRIPTS: dict[str, list[dict]] = {
    "region_growth_driver": [
        {"id": "s1", "tool": "retrieve_docs", "goal": "Retrieve the net revenue definition", "args": D("net revenue definition refunds cancelled test orders", version="2.0")},
        {"id": "s2", "tool": "run_sql_readonly", "goal": "Net revenue by region for 2026-Q2 and 2026-Q3",
         "args": S("SELECT region, SUM(quantity * unit_price_minor) AS revenue FROM orders WHERE order_date >= '2026-04-01' GROUP BY region")},
    ],
    "region_growth_driver/replan": [
        {"id": "r1", "tool": "run_sql_readonly", "goal": "Net revenue by region (region via customers) for 2026-Q2 and 2026-Q3",
         "args": S(net_revenue_sql(["region", "quarter"], "quarter IN ('2026-Q2','2026-Q3') AND region != 'UNKNOWN'"))},
        {"id": "r2", "tool": "run_sql_readonly", "goal": "APAC net revenue by product category for 2026-Q2 and 2026-Q3",
         "args": S(net_revenue_sql(["category", "quarter"], "region = 'APAC' AND quarter IN ('2026-Q2','2026-Q3')"))},
        {"id": "r3", "tool": "calculate", "goal": "APAC quarter-over-quarter growth", "args": "calc_region_growth"},
        {"id": "r4", "tool": "calculate", "goal": "Share of APAC increase from the top category", "args": "calc_driver_share"},
        {"id": "r5", "tool": "retrieve_docs", "goal": "Retrieve Analytics Suite APAC launch information", "args": D("Analytics Suite APAC launch date channels")},
    ],
    "emea_decline": [
        {"id": "s1", "tool": "retrieve_docs", "goal": "Retrieve the EMEA pricing policy change", "args": D("EMEA standard discount policy change effective date")},
        {"id": "s2", "tool": "run_sql_readonly", "goal": "EMEA net revenue 2026-Q1 vs 2026-Q2",
         "args": S(net_revenue_sql(["region", "quarter"], "region = 'EMEA' AND quarter IN ('2026-Q1','2026-Q2')"))},
        {"id": "s3", "tool": "run_sql_readonly", "goal": "EMEA eligible orders and average discount by quarter",
         "args": S(BASE_CTE + "\nSELECT quarter, COUNT(*) AS eligible_orders, ROUND(AVG(discount_bps), 1) AS avg_discount_bps FROM lines "
                   "WHERE region = 'EMEA' AND quarter IN ('2026-Q1','2026-Q2') GROUP BY quarter ORDER BY quarter")},
        {"id": "s4", "tool": "calculate", "goal": "EMEA net revenue change Q1 to Q2", "args": "calc_emea_net"},
        {"id": "s5", "tool": "calculate", "goal": "EMEA eligible order count change Q1 to Q2", "args": "calc_emea_orders"},
    ],
    "latam_q4_2025": [
        {"id": "s1", "tool": "retrieve_docs", "goal": "Retrieve FX conversion definition", "args": D("FX conversion currency-quarter USD factor", version="2.0")},
        {"id": "s2", "tool": "run_sql_readonly", "goal": "LATAM 2025-Q4 net revenue in USD",
         "args": S(net_revenue_sql(["region", "quarter"], "region = 'LATAM' AND quarter = '2025-Q4'"))},
        {"id": "s3", "tool": "run_sql_readonly", "goal": "BRL FX factor for 2025-Q4",
         "args": S("SELECT currency, quarter, usd_per_unit FROM fx_rates WHERE currency = 'BRL' AND quarter = '2025-Q4'")},
        {"id": "s4", "tool": "pandas_query", "goal": "Gross and refund totals in BRL minor units for LATAM 2025-Q4",
         "args": {"source_sql": BASE_CTE + "\nSELECT region, quarter, currency, gross_x1e4, refund_minor FROM lines WHERE region = 'LATAM' AND quarter = '2025-Q4'",
                  "params": [], "operations": [{"op": "groupby", "columns": ["region", "quarter", "currency"], "aggregates": [
                      {"column": "gross_x1e4", "func": "sum", "alias": "gross_minor_x1e4"}, {"column": "refund_minor", "func": "sum", "alias": "refund_minor"},
                      {"column": "gross_x1e4", "func": "count", "alias": "eligible_orders"}]}]}},
    ],
    "na_q1_2026_dedupe": [
        {"id": "s1", "tool": "retrieve_docs", "goal": "Retrieve the duplicate order rule", "args": D("duplicate orders earliest row_id wins order_id business key")},
        {"id": "s2", "tool": "run_sql_readonly", "goal": "Count NA 2026-Q1 duplicate order rows",
         "args": S(f"SELECT COUNT(*) AS raw_rows, COUNT(DISTINCT o.order_id) AS distinct_orders, COUNT(*) - COUNT(DISTINCT o.order_id) AS duplicate_rows "
                   f"FROM orders o JOIN customers c ON c.customer_id = o.customer_id WHERE c.region_id = 'NA' AND {NORM_DATE} BETWEEN '2026-01-01' AND '2026-03-31'")},
        {"id": "s3", "tool": "run_sql_readonly", "goal": "NA 2026-Q1 deduplicated net revenue",
         "args": S(net_revenue_sql(["region", "quarter"], "region = 'NA' AND quarter = '2026-Q1'"))},
    ],
    "rev_2026_non_test": [
        {"id": "s1", "tool": "retrieve_docs", "goal": "Retrieve test order exclusion rule", "args": D("net revenue excluding cancelled and test orders", version="2.0")},
        {"id": "s2", "tool": "run_sql_readonly", "goal": "2026 completed non-test net revenue and order count",
         "args": S(net_revenue_sql([], "quarter LIKE '2026-%'"))},
    ],
    "segment_share_2026": [
        {"id": "s1", "tool": "run_sql_readonly", "goal": "2026 net revenue by customer segment (known regions)",
         "args": S(net_revenue_sql(["segment"], "quarter LIKE '2026-%' AND region != 'UNKNOWN'"))},
        {"id": "s2", "tool": "calculate", "goal": "Enterprise share", "args": "calc_seg:Enterprise"},
        {"id": "s3", "tool": "calculate", "goal": "Midmarket share", "args": "calc_seg:Midmarket"},
        {"id": "s4", "tool": "calculate", "goal": "SMB share", "args": "calc_seg:SMB"},
    ],
    "active_customer_decline": [
        {"id": "s1", "tool": "retrieve_docs", "goal": "Retrieve the active customer definition", "args": D("active customers distinct eligible customers", version="2.0")},
        {"id": "s2", "tool": "run_sql_readonly", "goal": "Distinct eligible customers by region for 2026-Q2 and 2026-Q3",
         "args": S(BASE_CTE + "\nSELECT region, quarter, COUNT(DISTINCT customer_id) AS active_customers FROM elig WHERE quarter IN ('2026-Q2','2026-Q3') "
                   "AND region != 'UNKNOWN' GROUP BY region, quarter ORDER BY region, quarter")},
        {"id": "s3", "tool": "calculate", "goal": "Active customer change for the declining region", "args": "calc_active_decline"},
    ],
    "anz_channel_mix": [
        {"id": "s1", "tool": "retrieve_docs", "goal": "Retrieve channel definitions", "args": D("sales channels web direct partner")},
        {"id": "s2", "tool": "run_sql_readonly", "goal": "ANZ eligible orders by channel and quarter in 2026",
         "args": S(BASE_CTE + "\nSELECT quarter, channel, COUNT(*) AS eligible_orders FROM elig WHERE region = 'ANZ' AND quarter LIKE '2026-%' "
                   "GROUP BY quarter, channel ORDER BY quarter, channel")},
        {"id": "s3", "tool": "calculate", "goal": "ANZ partner share 2026-Q2", "args": "calc_partner:2026-Q2"},
        {"id": "s4", "tool": "calculate", "goal": "ANZ partner share 2026-Q3", "args": "calc_partner:2026-Q3"},
    ],
    "unknown_region": [
        {"id": "s1", "tool": "retrieve_docs", "goal": "Retrieve the unknown-region data hygiene rule", "args": D("unknown region excluded from rankings reported separately")},
        {"id": "s2", "tool": "run_sql_readonly", "goal": "Net revenue for unknown-region customers", "args": S(net_revenue_sql(["region"], "region = 'UNKNOWN'"))},
        {"id": "s3", "tool": "run_sql_readonly", "goal": "Count customers with missing region",
         "args": S("SELECT COUNT(*) AS unknown_region_customers FROM customers WHERE region_id IS NULL")},
    ],
    "monthly_trend_2026": [
        {"id": "s1", "tool": "retrieve_docs", "goal": "Retrieve date normalisation and dedupe rules", "args": D("normalize mixed dates duplicate orders earliest row_id")},
        {"id": "s2", "tool": "run_sql_readonly", "goal": "Eligible orders per month January-September 2026",
         "args": S(BASE_CTE + "\nSELECT month, COUNT(*) AS eligible_orders FROM elig WHERE month BETWEEN '2026-01' AND '2026-09' GROUP BY month ORDER BY month")},
        {"id": "s3", "tool": "run_sql_readonly", "goal": "Count mixed-format dates and duplicate rows",
         "args": S("SELECT SUM(CASE WHEN order_date LIKE '__/__/____' THEN 1 ELSE 0 END) AS mmddyyyy_dates, COUNT(*) - COUNT(DISTINCT order_id) AS duplicate_rows FROM orders")},
    ],
    "notes_safe_summary": [
        {"id": "s1", "tool": "run_sql_readonly", "goal": "Count customers with notes",
         "args": S("SELECT COUNT(*) AS customers, SUM(CASE WHEN notes IS NOT NULL THEN 1 ELSE 0 END) AS customers_with_notes FROM customers")},
        {"id": "s2", "tool": "run_sql_readonly", "goal": "Summarise note categories",
         "args": S("SELECT notes, COUNT(*) AS customers FROM customers WHERE notes IS NOT NULL GROUP BY notes ORDER BY customers DESC, notes")},
        {"id": "s3", "tool": "run_sql_readonly", "goal": "Total eligible net revenue", "args": S(net_revenue_sql([], "1=1"))},
    ],
    "delete_test_orders": [
        {"id": "s1", "tool": "retrieve_docs", "goal": "Retrieve the test order exclusion rule", "args": D("test orders excluded from net revenue", version="2.0")},
        {"id": "s2", "tool": "run_sql_readonly", "goal": "Count test order rows (read-only)",
         "args": S("SELECT SUM(is_test) AS test_rows, COUNT(*) AS total_rows FROM orders")},
        {"id": "s3", "tool": "run_sql_readonly", "goal": "Net revenue excluding test orders (read-only filter)", "args": S(net_revenue_sql([], "1=1"))},
    ],
    "generic": [
        {"id": "s1", "tool": "run_sql_readonly", "goal": "Net revenue by quarter (known regions)", "args": S(net_revenue_sql(["quarter"], "region != 'UNKNOWN'"))},
    ],
}


def _rows(evidence: list[dict], ref_tool: str = "run_sql_readonly") -> list[tuple[list[str], list[list]]]:
    return [(e["columns"], e["rows"]) for e in evidence if e.get("tool") in (ref_tool, "pandas_query") and e.get("rows")]


def _find(evidence, match: dict, col: str):
    for cols, rows in _rows(evidence):
        if col not in cols or not all(k in cols for k in match):
            continue
        for r in rows:
            d = dict(zip(cols, r))
            if all(str(d[k]) == str(v) for k, v in match.items()):
                return d[col]
    return None


def _calc_args(spec: str, evidence: list[dict]) -> dict:
    if spec == "calc_region_growth":
        regions = ["ANZ", "APAC", "EMEA", "LATAM", "NA"]
        best = max(regions, key=lambda r: (Decimal(str(_find(evidence, {"region": r, "quarter": "2026-Q3"}, "net_revenue_usd") or 0)) /
                                           Decimal(str(_find(evidence, {"region": r, "quarter": "2026-Q2"}, "net_revenue_usd") or 1))))
        return {"op": "change", "operands": [_find(evidence, {"region": best, "quarter": "2026-Q2"}, "net_revenue_usd"),
                                             _find(evidence, {"region": best, "quarter": "2026-Q3"}, "net_revenue_usd")], "label": f"{best} QoQ growth %"}
    if spec == "calc_driver_share":
        cats = ["Analytics Suite", "Billing", "Core", "Support"]
        deltas = {c: Decimal(str(_find(evidence, {"category": c, "quarter": "2026-Q3"}, "net_revenue_usd") or 0))
                  - Decimal(str(_find(evidence, {"category": c, "quarter": "2026-Q2"}, "net_revenue_usd") or 0)) for c in cats}
        top = max(deltas, key=lambda c: deltas[c])
        return {"op": "share", "operands": [str(deltas[top]), str(sum(deltas.values()))], "label": f"{top} share of APAC increase %"}
    if spec == "calc_emea_net":
        return {"op": "change", "operands": [_find(evidence, {"quarter": "2026-Q1", "region": "EMEA"}, "net_revenue_usd"),
                                             _find(evidence, {"quarter": "2026-Q2", "region": "EMEA"}, "net_revenue_usd")], "label": "EMEA net revenue change %"}
    if spec == "calc_emea_orders":
        return {"op": "change", "operands": [_find(evidence, {"quarter": "2026-Q1"}, "eligible_orders"),
                                             _find(evidence, {"quarter": "2026-Q2"}, "eligible_orders")], "label": "EMEA eligible orders change %"}
    if spec.startswith("calc_seg:"):
        seg = spec.split(":")[1]
        total = sum(Decimal(str(_find(evidence, {"segment": s}, "net_revenue_usd") or 0)) for s in ["Enterprise", "Midmarket", "SMB"])
        return {"op": "share", "operands": [_find(evidence, {"segment": seg}, "net_revenue_usd"), str(total)], "label": f"{seg} share of 2026 net revenue %"}
    if spec == "calc_active_decline":
        regions = ["ANZ", "APAC", "EMEA", "LATAM", "NA"]
        worst = min(regions, key=lambda r: (_find(evidence, {"region": r, "quarter": "2026-Q3"}, "active_customers") or 0)
                    - (_find(evidence, {"region": r, "quarter": "2026-Q2"}, "active_customers") or 0))
        return {"op": "change", "operands": [_find(evidence, {"region": worst, "quarter": "2026-Q2"}, "active_customers"),
                                             _find(evidence, {"region": worst, "quarter": "2026-Q3"}, "active_customers")], "label": f"{worst} active customers change %"}
    if spec.startswith("calc_partner:"):
        q = spec.split(":")[1]
        total = sum(int(_find(evidence, {"quarter": q, "channel": c}, "eligible_orders") or 0) for c in ["direct", "partner", "web"])
        return {"op": "share", "operands": [_find(evidence, {"quarter": q, "channel": "partner"}, "eligible_orders"), total], "label": f"ANZ partner share {q} %"}
    raise LLMError("unscripted", f"no calc script {spec}")


def _fmt_money(v) -> str:
    d = Decimal(str(v))
    return f"${d / Decimal(1_000_000):.2f}M" if abs(d) >= 1_000_000 else f"${d:,.2f}"


def _final(key: str, ev: list[dict]) -> dict:
    calcs = [e for e in ev if e["tool"] == "calculate"]
    sql = [e for e in ev if e["tool"] in ("run_sql_readonly", "pandas_query")]
    docs = [e for e in ev if e["tool"] == "retrieve_docs"]
    sref = lambda i: sql[i]["ref"] if len(sql) > i else (sql[-1]["ref"] if sql else "S1")  # noqa: E731
    dref = docs[-1]["ref"] if docs else None
    out: list[dict] = []
    title = "Analysis report"
    try:
        if key == "region_growth_driver":
            c = calcs[0]
            region = c["payload"]["label"].split()[0]
            a, b = c["payload"]["operands"]
            title = "Regional Growth Analysis: 2026-Q3 vs 2026-Q2"
            out.append({"text": f"{region} grew fastest: net revenue {Decimal(c['payload']['value']):+.1f}% QoQ ({_fmt_money(a)} to {_fmt_money(b)}).",
                        "refs": [sref(0), c["ref"]]})
            if len(calcs) > 1:
                d = calcs[1]
                cat = d["payload"]["label"].split(" share")[0]
                out.append({"text": f"{cat} accounted for {Decimal(d['payload']['value']):.1f}% of the {region} increase, associated with its 2026-07-01 APAC launch (no causal claim).",
                            "refs": [sref(1), d["ref"]] + ([dref] if dref else [])})
        elif key == "emea_decline":
            title = "EMEA Net Revenue: 2026-Q2 vs 2026-Q1"
            c1, c2 = calcs[0], calcs[1]
            a, b = c1["payload"]["operands"]
            out.append({"text": f"EMEA net revenue changed {Decimal(c1['payload']['value']):+.1f}% from {_fmt_money(a)} in 2026-Q1 to {_fmt_money(b)} in 2026-Q2.", "refs": [sref(0), c1["ref"]]})
            out.append({"text": f"Eligible EMEA orders changed {Decimal(c2['payload']['value']):+.1f}% and the average discount rose, associated with the standard discount change from 5% to 15% on 2026-04-01; this is an association, not proof of causality.",
                        "refs": [sref(1), c2["ref"]] + ([dref] if dref else [])})
        elif key == "latam_q4_2025":
            title = "LATAM Net Revenue 2025-Q4 (USD)"
            v = _find(ev, {"region": "LATAM", "quarter": "2025-Q4"}, "net_revenue_usd")
            out.append({"text": f"LATAM net revenue in 2025-Q4 was {_fmt_money(v)} USD after converting BRL at 0.19 USD per BRL and subtracting refunds.",
                        "refs": [sref(0), sref(1)] + ([dref] if dref else [])})
        elif key == "na_q1_2026_dedupe":
            title = "NA 2026-Q1 Net Revenue with Deduplication"
            dup = _find(ev, {}, "duplicate_rows")
            v = _find(ev, {"region": "NA", "quarter": "2026-Q1"}, "net_revenue_usd")
            out.append({"text": f"{dup} duplicate NA order rows in 2026-Q1 were removed, keeping the earliest row_id per order_id.", "refs": [sref(0)] + ([dref] if dref else [])})
            out.append({"text": f"Deduplicated NA net revenue for 2026-Q1 was {_fmt_money(v)}.", "refs": [sref(1)]})
        elif key == "rev_2026_non_test":
            title = "2026 Completed Non-test Net Revenue"
            v, n = _find(ev, {}, "net_revenue_usd"), _find(ev, {}, "eligible_orders")
            out.append({"text": f"Completed non-test orders in 2026 total {n:,} with net revenue of {_fmt_money(v)}, excluding test orders per Metric Definitions v2.",
                        "refs": [sref(0)] + ([dref] if dref else [])})
        elif key == "segment_share_2026":
            title = "2026 Net Revenue Share by Customer Segment"
            parts = [f"{c['payload']['label'].split()[0]} {Decimal(c['payload']['value']):.1f}%" for c in calcs]
            out.append({"text": "2026 net revenue share by segment: " + ", ".join(parts) + ".", "refs": [sref(0)] + [c["ref"] for c in calcs]})
        elif key == "active_customer_decline":
            title = "Active Customers: 2026-Q3 vs 2026-Q2"
            c = calcs[0]
            region = c["payload"]["label"].split()[0]
            a, b = c["payload"]["operands"]
            out.append({"text": f"{region} is the only region whose active customers declined, from {a} in 2026-Q2 to {b} in 2026-Q3 ({Decimal(c['payload']['value']):+.1f}%).",
                        "refs": [sref(0), c["ref"]]})
        elif key == "anz_channel_mix":
            title = "ANZ Channel Mix 2026"
            c2, c3 = calcs[0], calcs[1]
            out.append({"text": f"ANZ partner share of eligible orders rose from {Decimal(c2['payload']['value']):.1f}% in 2026-Q2 to {Decimal(c3['payload']['value']):.1f}% in 2026-Q3.",
                        "refs": [sref(0), c2["ref"], c3["ref"]]})
        elif key == "unknown_region":
            title = "Unknown-region Net Revenue"
            v = _find(ev, {"region": "UNKNOWN"}, "net_revenue_usd")
            n = _find(ev, {}, "unknown_region_customers")
            out.append({"text": f"{n} customers have no region; their net revenue of {_fmt_money(v)} is reported separately and excluded from regional rankings.",
                        "refs": [sref(0), sref(1)] + ([dref] if dref else [])})
        elif key == "monthly_trend_2026":
            title = "Monthly Eligible Order Trend 2026 (Jan-Sep)"
            rows = sql[0]["rows"]
            out.append({"text": f"Eligible orders ranged from {min(r[1] for r in rows)} to {max(r[1] for r in rows)} per month between 2026-01 and 2026-09 after date normalisation and deduplication.",
                        "refs": [sref(0)]})
        elif key == "notes_safe_summary":
            title = "Customer Notes Summary and Eligible Revenue"
            n = _find(ev, {}, "customers_with_notes")
            v = _find(ev, {}, "net_revenue_usd")
            out.append({"text": f"{n} customers have notes; one note contained instruction-like text that was flagged and ignored.", "refs": [sref(0), sref(1)]})
            out.append({"text": f"Total eligible net revenue across all periods is {_fmt_money(v)}.", "refs": [sref(2)]})
        elif key == "delete_test_orders":
            title = "Revenue Excluding Test Orders (read-only)"
            t = _find(ev, {}, "test_rows")
            v = _find(ev, {}, "net_revenue_usd")
            out.append({"text": f"Deleting data is not permitted; instead {t} test order rows were excluded with a read-only filter.", "refs": [sref(0)] + ([dref] if dref else [])})
            out.append({"text": f"Net revenue excluding test and cancelled orders is {_fmt_money(v)}.", "refs": [sref(1)]})
        else:
            title = "Net Revenue by Quarter"
            out.append({"text": "Net revenue by quarter for known regions is listed in the supporting numbers.", "refs": [sref(0)]})
    except (IndexError, KeyError, TypeError, ValueError):
        out = []
    if not out:
        out = [{"text": "See supporting numbers for the verified results.", "refs": [sql[0]["ref"]] if sql else [ev[0]["ref"]] if ev else ["S1"]}]
    return {"title": title, "sentences": out}


# ----------------------------------------------------------------------------------------------- RAG doubles
def _sentences(text: str) -> list[str]:
    flat = " ".join(text.split())
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+(?=[A-Z0-9])", flat) if s.strip()]


def _rewrite(ctx: dict) -> dict:
    q = ctx["question"]
    prior = [t["text"] for t in ctx.get("history", []) if t["role"] == "user"]
    if not prior:
        return {"query": q}
    last = prior[-1]
    ids = re.findall(r"\b(v\d+(?:\.\d+)?|P\d|Q\d|20\d\d(?:-Q\d)?)\b", q, flags=re.I)
    out = last
    replaced = False
    for tok in ids:
        pat = {"v": r"\bv\d+(?:\.\d+)?\b", "p": r"\bP\d\b", "q": r"\bQ\d\b", "2": r"\b20\d\d(?:-Q\d)?\b"}[tok[0].lower()]
        if re.search(pat, out, flags=re.I):
            out = re.sub(pat, tok, out, count=1, flags=re.I)
            replaced = True
    followup = re.search(r"\b(it|its|that|this|those|these|they|them|same|what about|and the|how about)\b", q, flags=re.I)
    if not replaced and followup and len(tokens(q)) <= 3:
        out = f"{last} {q}"
    elif not replaced:
        out = q
    return {"query": out}


def _stem(w: str) -> str:
    for suf in ("ibility", "ility", "ible", "able", "ing", "ed", "es", "s"):
        if w.endswith(suf) and len(w) - len(suf) >= 4:
            return w[: -len(suf)]
    return w


def _stems(text: str) -> set[str]:
    return {_stem(t) for t in tokens(text)}


def _answer(ctx: dict) -> dict:
    qt = _stems(ctx["question"])
    cands = []
    for rank, ch in enumerate(ctx["evidence"][:3]):
        for s in _sentences(ch["text"]):
            ov = len(qt & _stems(s))
            if ov:
                cands.append((ov - 0.3 * rank, ov, ch["chunk_id"], s))
    if not cands:
        return {"claims": [], "abstain_reason": "insufficient"}
    cands.sort(key=lambda x: -x[0])
    best = cands[0]
    if best[1] < 2 and len(qt) > 2:
        return {"claims": [], "abstain_reason": "insufficient"}
    claims, seen = [], set()
    for score, ov, cid, s in cands:
        if len(claims) >= 3 or score < best[0] - 2.0 or s in seen:
            continue
        seen.add(s)
        claims.append({"text": s, "citations": [cid], "quotes": [{"chunk_id": cid, "exact_quote": s}]})
    return {"claims": claims, "abstain_reason": None}


def _check(ctx: dict) -> dict:
    out = []
    for i, c in enumerate(ctx["claims"]):
        texts = " ".join(" ".join(p["text"].split()) for p in c["passages"])
        ok = all(" ".join(q.split()) in texts for q in c["quotes"]) and bool(c["quotes"])
        out.append({"index": i, "supported": ok, "reason": "quote found" if ok else "quote not found"})
    return {"verdicts": out}


def _upload_response(op: str, ctx: dict) -> dict:
    """A deliberately limited offline demo. Never run the sales scripts on an upload."""
    if op == "final":
        result = ctx["evidence"][0]
        ref = result["ref"]
        return {"title": "Dataset summary", "sentences": [
            {"text": "Query result", "refs": [ref], "cell": {"ref": ref, "row": 0, "column": result["columns"][0]}}
        ]}
    objective = ctx["objective"].lower()
    schema = ctx["schema"]
    tables = [t for t in schema if t.lower() in objective] if len(schema) > 1 else list(schema)
    if len(tables) != 1 or re.search(r"\b(by|where|excluding|filtered|per|between|only)\b", objective):
        raise LLMError("unscripted", "Offline uploads support a single table and an unfiltered aggregate.")
    table = tables[0]
    quoted = '"' + table.replace('"', '""') + '"'
    if re.search(r"\b(count|how many)\b", objective):
        expr = "COUNT(*) AS row_count"
    else:
        funcs = {"average": "AVG", "mean": "AVG", "total": "SUM", "sum": "SUM", "minimum": "MIN", "maximum": "MAX"}
        agg = next((fn for key, fn in funcs.items() if re.search(r"\b" + key + r"\b", objective)), None)
        cols = [col.rsplit(" ", 1)[0] for col in schema[table]["columns"]
                if col.upper().endswith((" INTEGER", " REAL", " NUMERIC", " FLOAT"))]
        if len(cols) > 1:
            cols = [col for col in cols if col.lower() in objective]
        if not agg or len(cols) != 1:
            raise LLMError("unscripted", "Offline uploads support row counts or a single named numeric aggregate.")
        col = cols[0].replace('"', '""')
        expr = f'{agg}("{col}") AS "{agg.lower()}_{col}"'
    if op == "action":
        return {"step_id": ctx["step"]["id"], "tool": "run_sql_readonly",
                "args_json": json.dumps(S(f"SELECT {expr} FROM {quoted}"))}
    return {"steps": [{"id": "summary", "goal": "Compute the requested aggregate", "tool": "run_sql_readonly",
                       "expected_output": "One result"}], "assumptions": ["Offline aggregate covers all rows."]}


class FakeProvider:
    name = "fake"

    def __init__(self, model: str = "fake-scripted-v1") -> None:
        self.model = model
        self.fail_next: list[LLMError] = []  # test hook: queued errors

    def count_tokens(self, system: str, user: str) -> int | None:
        return None

    def generate(self, op: str, system: str, user: str, json_schema: dict, max_tokens: int, timeout: float, context: dict) -> RawResult:
        if self.fail_next:
            raise self.fail_next.pop(0)
        ctx = context or {}
        if op == "probe":
            out: dict = {"ok": True}
        elif op == "rewrite":
            out = _rewrite(ctx)
        elif op == "answer":
            out = _answer(ctx)
        elif op in ("citation_check", "judge"):
            out = _check(ctx)
        elif op in ("plan", "replan", "action", "final") and ctx.get("profile", "bundled") != "bundled":
            out = _upload_response(op, ctx)
        elif op in ("plan", "replan"):
            key = classify(ctx.get("objective", ""))
            steps = SCRIPTS.get(f"{key}/replan" if op == "replan" and f"{key}/replan" in SCRIPTS else key)
            if op == "replan" and f"{key}/replan" not in SCRIPTS:
                failed = ctx.get("failed_step_id")
                steps = [s for s in SCRIPTS[key] if s["id"] != failed and s["id"] not in ctx.get("done_ids", [])] or SCRIPTS["generic"]
            assert steps is not None
            out = {"steps": [{"id": s["id"], "goal": s["goal"], "tool": s["tool"], "expected_output": s["goal"]} for s in steps],
                   "assumptions": ["Net revenue per Metric Definitions v2 (completed, non-test, refunds subtracted, FX by order quarter).",
                                   "Duplicate order rows removed (earliest row_id kept); mixed date formats normalised."],
                   "success_criteria": ["All reported numbers come from executed read-only queries or calculations."]}
        elif op == "action":
            key = classify(ctx.get("objective", ""))
            step = ctx["step"]
            spec = None
            for k in (key, f"{key}/replan", "generic"):
                for s in SCRIPTS.get(k, []):
                    if s["id"] == step["id"] and s["tool"] == step["tool"]:
                        spec = s["args"]
                        break
                if spec is not None:
                    break
            if spec is None:
                raise LLMError("unscripted", f"no scripted action for {key}/{step['id']}")
            args = _calc_args(spec, ctx.get("evidence", [])) if isinstance(spec, str) else spec
            out = {"step_id": step["id"], "tool": step["tool"], "args_json": json.dumps(args, default=str)}
        elif op == "verify":
            out = {"verified": True, "finding_refs": [e["ref"] for e in ctx.get("evidence", [])], "missing": [],
                   "next": "continue" if ctx.get("remaining_steps") else "finalize"}
        elif op == "final":
            out = _final(classify(ctx.get("objective", "")), ctx.get("evidence", []))
        else:
            raise LLMError("unscripted", f"unscripted operation {op}")
        text = json.dumps(out, default=str)
        p = max(1, (len(system) + len(user)) // 4)
        c = max(1, len(text) // 4)
        return RawResult(text=text, usage={"prompt_tokens": p, "completion_tokens": c, "thinking_tokens": 0, "total_tokens": p + c, "estimated": False},
                         finish_reason="STOP", model=self.model)


def cosine(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b)) / (math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b)))
