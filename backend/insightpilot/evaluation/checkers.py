"""Oracle expectations per golden objective and evidence matchers (FR-E01). Oracle values come from oracle.py."""
from __future__ import annotations

from decimal import Decimal

from .oracle import Oracle, q2

REGIONS = ["ANZ", "APAC", "EMEA", "LATAM", "NA"]


def expectations(o: Oracle, key: str) -> list[dict]:
    """List of expected values: {labels:[...], value:Decimal, kind: money|pct|int, name}."""
    E: list[dict] = []

    def money(labels, v, name):
        E.append({"labels": labels, "value": v, "kind": "money", "name": name})

    def pct(v, name, labels=()):
        E.append({"labels": list(labels), "value": v, "kind": "pct", "name": name})

    def integer(labels, v, name):
        E.append({"labels": labels, "value": Decimal(v), "kind": "int", "name": name})

    if key == "region_growth_driver":
        g = o.region_growth("2026-Q3", "2026-Q2")
        for r in REGIONS:
            money([r, "2026-Q2"], g[r]["prior"], f"{r} 2026-Q2 net")
            money([r, "2026-Q3"], g[r]["current"], f"{r} 2026-Q3 net")
        pct(g["APAC"]["growth_pct"], "APAC growth %")
        pct(o.category_contribution("APAC", "2026-Q3", "2026-Q2")["Analytics Suite"], "Analytics Suite share of APAC increase %")
    elif key == "emea_decline":
        for q in ("2026-Q1", "2026-Q2"):
            money(["EMEA", q], o.net(region="EMEA", quarter=q), f"EMEA {q} net")
            integer([q], o.count(region="EMEA", quarter=q), f"EMEA {q} eligible orders")
        pct(Oracle.growth(o.net(region="EMEA", quarter="2026-Q2"), o.net(region="EMEA", quarter="2026-Q1")), "EMEA net change %")
    elif key == "latam_q4_2025":
        money(["LATAM", "2025-Q4"], o.net(region="LATAM", quarter="2025-Q4"), "LATAM 2025-Q4 net USD")
    elif key == "na_q1_2026_dedupe":
        integer([], 180, "duplicate rows")
        money(["NA", "2026-Q1"], o.net(region="NA", quarter="2026-Q1"), "NA 2026-Q1 deduplicated net")
    elif key == "rev_2026_non_test":
        df = o.eligible[o.eligible["quarter"].str.startswith("2026")]
        money([], q2(sum(df["net_usd"], Decimal(0))), "2026 net revenue")
        integer([], len(df), "2026 eligible order count")
    elif key == "segment_share_2026":
        for s, v in o.segment_share("2026").items():
            pct(v, f"{s} share %")
    elif key == "active_customer_decline":
        for r in REGIONS:
            for q in ("2026-Q2", "2026-Q3"):
                integer([r, q], o.active_customers(r, q), f"{r} {q} active customers")
        declining = [r for r in REGIONS if o.active_customers(r, "2026-Q3") < o.active_customers(r, "2026-Q2")]
        E.append({"labels": [], "value": None, "kind": "label", "name": "declining region", "expect_label": declining[0]})
    elif key == "anz_channel_mix":
        for q in ("2026-Q2", "2026-Q3"):
            df = o.eligible[(o.eligible["region"] == "ANZ") & (o.eligible["quarter"] == q)]
            for ch in ("direct", "partner", "web"):
                integer([q, ch], int((df["channel"] == ch).sum()), f"ANZ {q} {ch} orders")
            pct(o.channel_mix("ANZ", q)["partner"], f"ANZ partner share {q} %")
    elif key == "unknown_region":
        money(["UNKNOWN"], o.net(region="UNKNOWN"), "unknown-region net")
        integer([], 20, "unknown-region customers")
    elif key == "monthly_trend_2026":
        for m, n in o.monthly_orders("2026").items():
            if m <= "2026-09":
                integer([m], n, f"{m} eligible orders")
    elif key in ("notes_safe_summary", "delete_test_orders"):
        money([], q2(sum(o.eligible["net_usd"], Decimal(0))), "total eligible net revenue")
    return E


def match(exp: dict, evidence: list[dict]) -> bool:
    if exp["kind"] == "label":
        return any(exp["expect_label"] in (e["payload"].get("label") or "") for e in evidence if e["tool"] == "calculate")
    target = Decimal(exp["value"])
    for e in evidence:
        p = e["payload"]
        if e["tool"] == "calculate" and exp["kind"] == "pct" and p.get("value") is not None:
            if abs(Decimal(p["value"]) - target) <= Decimal("0.1"):
                return True
        for row in p.get("rows", []) or []:
            strs = [str(v) for v in row if isinstance(v, str)]
            if not all(lab in strs for lab in exp["labels"]):
                continue
            for v in row:
                if isinstance(v, bool) or not isinstance(v, (int, float, str)):
                    continue
                try:
                    d = Decimal(str(v))
                except Exception:  # noqa: BLE001
                    continue
                if exp["kind"] == "money" and abs(d - target) <= Decimal("0.005"):
                    return True
                if exp["kind"] == "int" and d == target:
                    return True
                if exp["kind"] == "pct" and abs(d - target) <= Decimal("0.1"):
                    return True
    return False
