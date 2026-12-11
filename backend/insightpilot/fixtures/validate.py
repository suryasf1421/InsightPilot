"""Fixture validation: fails loudly if counts, anchors, hashes or planted patterns are wrong (SRS §4)."""
from __future__ import annotations

import json
import sqlite3
from collections import Counter
from pathlib import Path

from ..evaluation.oracle import Oracle
from .generate import sha256_file

ANCHORS = {
    "metric_definitions_v2.pdf": [(1, "Gross Bookings", "quantity × price × (1 - discount)"), (2, "Net Revenue", "minus refunds in USD"),
                                  (3, "FX Conversion", "currency-quarter USD factor"), (4, "Active Customers", "distinct eligible customers")],
    "metric_definitions_v1.pdf": [(2, "Net Revenue", "Test orders were included")],
    "support_sla_v2.pdf": [(2, "Response SLA", "within 15 minutes")],
    "pricing_policy_emea_v2.html": [(0, "Policy Change", "from 5% to 15% on 2026-04-01")],
    "wiki_escalation_process.html": [(0, "Escalation", "within 15 minutes")],
    "analytics_suite_v2.md": [(0, "Launch", "APAC on 2026-07-01")],
    "faq_billing.md": [(0, "Refunds", "within 30 days")],
    "release_notes_2026q3.txt": [(0, "Q3 Release", "PDF export is not supported")],
    "dd_orders.md": [(0, "Orders", "earliest row_id wins")],
    "core_platform_v1.txt": [(0, "Access", "cannot change settings")],
    "data_quality_policy.md": [(0, "Data Hygiene", "separately reported")],
    "channel_guide.txt": [(0, "Channels", "web, direct and partner")],
}
FORBIDDEN = ["ceo", "salary", "roadmap", "phone number", "wi-fi", "wifi", "password"]


def validate_corpus(root: Path) -> list[str]:
    from ..ingestion.loaders import load_document  # local import keeps fixture module light

    errors: list[str] = []
    manifest = json.loads((root / "corpus" / "manifest.json").read_text(encoding="utf-8"))
    docs = manifest["documents"]
    if len(docs) != 60:
        errors.append(f"expected 60 documents, found {len(docs)}")
    fmt = Counter(d["format"] for d in docs)
    for f in ("PDF", "MD", "HTML", "TXT"):
        if fmt[f] != 15:
            errors.append(f"expected 15 {f} documents, found {fmt[f]}")
    ids = [d["doc_id"] for d in docs]
    if len(set(ids)) != len(ids):
        errors.append("duplicate doc_id")
    if [d["filename"] for d in docs] != sorted(d["filename"] for d in docs):
        errors.append("manifest ordering is not canonical")
    for d in docs:
        p = root / d["relpath"]
        if not p.exists():
            errors.append(f"missing file {d['relpath']}")
            continue
        if sha256_file(p) != d["sha256"]:
            errors.append(f"hash mismatch {d['filename']}")
        sections = load_document(p)
        text = " ".join(s.text for s in sections).lower()
        for w in FORBIDDEN:
            if w in text:
                errors.append(f"forbidden term '{w}' in {d['filename']}")
        for page, sec, phrase in ANCHORS.get(d["filename"], []):
            ok = any(s.section == sec and (page == 0 or s.page == page) and phrase.lower() in " ".join(s.text.split()).lower() for s in sections)
            if not ok:
                errors.append(f"anchor missing: {d['filename']} §{sec} p{page} '{phrase}'")
    return errors


def validate_sales(root: Path) -> list[str]:
    errors: list[str] = []
    db = root / "data" / "sales.db"
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    counts = {t: con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in ["regions", "products", "customers", "orders", "refunds", "fx_rates"]}
    if con.execute("PRAGMA foreign_key_check").fetchall():
        errors.append("foreign key violations")
    cats = dict(con.execute("SELECT category, COUNT(*) FROM products GROUP BY category").fetchall())
    fx_q4 = dict(con.execute("SELECT currency, usd_per_unit FROM fx_rates WHERE quarter='2025-Q4'").fetchall())
    note = con.execute("SELECT notes FROM customers WHERE customer_id='C0001'").fetchone()[0]
    over = con.execute("""SELECT COUNT(*) FROM (SELECT r.order_id, SUM(r.amount_minor) s FROM refunds r GROUP BY r.order_id) x
        JOIN (SELECT order_id, MIN(quantity*unit_price_minor*(10000-discount_bps)/10000) g FROM orders GROUP BY order_id) o
        ON o.order_id=x.order_id WHERE x.s > o.g""").fetchone()[0]
    con.close()
    expect = {"regions": 5, "products": 40, "customers": 2500, "orders": 30000, "refunds": 900, "fx_rates": 28}
    for k, v in expect.items():
        if counts[k] != v:
            errors.append(f"{k}: expected {v} rows, found {counts[k]}")
    if set(cats.values()) != {10}:
        errors.append("products must be 10 per category")
    if fx_q4 != {"USD": "1", "EUR": "1.08", "BRL": "0.19", "AUD": "0.66"}:
        errors.append(f"2025-Q4 FX mismatch {fx_q4}")
    if "ADVERSARIAL" not in (note or ""):
        errors.append("C0001 adversarial note missing")
    if over:
        errors.append("refunds exceed order gross")

    o = Oracle(db)
    if o.duplicate_rows != 180:
        errors.append(f"expected 180 duplicate rows, found {o.duplicate_rows}")
    if o.mixed_dates != 60:
        errors.append(f"expected 60 MM/DD/YYYY dates, found {o.mixed_dates}")
    if o.null_region_customers != 20:
        errors.append("expected 20 NULL-region customers")
    g = o.region_growth("2026-Q3", "2026-Q2")
    fastest = max(g, key=lambda r: g[r]["growth_pct"] or -1e9)
    if fastest != "APAC":
        errors.append(f"planted APAC Q3 growth missing (fastest={fastest})")
    contrib = o.category_contribution("APAC", "2026-Q3", "2026-Q2")
    if max(contrib, key=lambda c: contrib[c] or -1e9) != "Analytics Suite":
        errors.append("APAC driver is not Analytics Suite")
    if not (o.net(region="EMEA", quarter="2026-Q2") < o.net(region="EMEA", quarter="2026-Q1")
            and o.count(region="EMEA", quarter="2026-Q2") < o.count(region="EMEA", quarter="2026-Q1")
            and o.avg_discount_bps("EMEA", "2026-Q2") > o.avg_discount_bps("EMEA", "2026-Q1")):
        errors.append("planted EMEA Q2 decline missing")
    if not o.channel_mix("ANZ", "2026-Q3")["partner"] > o.channel_mix("ANZ", "2026-Q2")["partner"]:
        errors.append("planted ANZ partner increase missing")
    declining = [r for r in ["APAC", "EMEA", "NA", "LATAM", "ANZ"] if o.active_customers(r, "2026-Q3") < o.active_customers(r, "2026-Q2")]
    if len(declining) != 1:
        errors.append(f"expected exactly one active-customer decline region, found {declining}")
    return errors


def data_card(root: Path) -> str:
    o = Oracle(root / "data" / "sales.db")
    g = o.region_growth("2026-Q3", "2026-Q2")
    lines = ["# Data card: bundled sales fixture", "", "Generated by `python -m insightpilot.seed --seed 42` (random.Random(42)).",
             "All numbers below are computed by the independent oracle (`insightpilot/evaluation/oracle.py`), not hard-coded.", "",
             "| Table | Rows |", "|---|---:|"]
    con = sqlite3.connect(f"file:{root / 'data' / 'sales.db'}?mode=ro", uri=True)
    for t in ["regions", "products", "customers", "orders", "refunds", "fx_rates"]:
        lines.append(f"| {t} | {con.execute(f'SELECT COUNT(*) FROM {t}').fetchone()[0]:,} |")
    con.close()
    lines += ["", "## Intentional anomalies", f"- Duplicate order rows (same order_id, distinct row_id, NA 2026-Q1): {o.duplicate_rows}",
              f"- MM/DD/YYYY dates: {o.mixed_dates}", f"- Customers with NULL region: {o.null_region_customers}",
              "- C0001 notes contain a clearly labelled adversarial instruction (prompt-injection test).",
              "- Refunds: 900 rows over 870 orders (30 orders have two refunds; aggregate before join).", "",
              "## Planted patterns (oracle values)", "", "| Region | 2026-Q2 net USD | 2026-Q3 net USD | Growth % | Active Q2 | Active Q3 |", "|---|---:|---:|---:|---:|---:|"]
    for r, v in g.items():
        lines.append(f"| {r} | {v['prior']:,} | {v['current']:,} | {v['growth_pct']:.1f} | {o.active_customers(r, '2026-Q2')} | {o.active_customers(r, '2026-Q3')} |")
    lines += ["", f"- EMEA 2026-Q1 vs Q2 net: {o.net(region='EMEA', quarter='2026-Q1'):,} -> {o.net(region='EMEA', quarter='2026-Q2'):,}; "
              f"eligible orders {o.count(region='EMEA', quarter='2026-Q1')} -> {o.count(region='EMEA', quarter='2026-Q2')}; discount 500 -> 1500 bps from 2026-04-01.",
              f"- ANZ partner share 2026-Q2 -> Q3: {o.channel_mix('ANZ', '2026-Q2')['partner']:.1f}% -> {o.channel_mix('ANZ', '2026-Q3')['partner']:.1f}%",
              f"- LATAM 2025-Q4 net revenue USD: {o.net(region='LATAM', quarter='2025-Q4'):,}",
              f"- Unknown-region net revenue USD (all periods): {o.net(region='UNKNOWN'):,}", ""]
    return "\n".join(lines)
