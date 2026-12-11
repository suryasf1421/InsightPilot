"""Canonical SQL building blocks for the bundled sales fixture (shared with the planner prompt).

These encode the documented metric semantics (dedupe by smallest row_id, mixed-date normalisation,
v2 exclusions, refunds aggregated before join, integer-safe money then FX per currency-quarter).
"""
from __future__ import annotations

BASE_CTE = """WITH dedup AS (
  SELECT o.* FROM orders o
  JOIN (SELECT order_id, MIN(row_id) AS keep_id FROM orders GROUP BY order_id) k ON k.keep_id = o.row_id
), norm AS (
  SELECT d.*, CASE WHEN d.order_date LIKE '__/__/____'
    THEN substr(d.order_date,7,4)||'-'||substr(d.order_date,1,2)||'-'||substr(d.order_date,4,2)
    ELSE d.order_date END AS odate
  FROM dedup d
), elig AS (
  SELECT n.*, COALESCE(c.region_id,'UNKNOWN') AS region, c.segment, p.category,
    substr(n.odate,1,4)||'-Q'||((CAST(substr(n.odate,6,2) AS INTEGER)+2)/3) AS quarter,
    substr(n.odate,1,7) AS month
  FROM norm n JOIN customers c ON c.customer_id = n.customer_id JOIN products p ON p.product_id = n.product_id
  WHERE n.status = 'completed' AND n.is_test = 0
), ref AS (
  SELECT order_id, SUM(amount_minor) AS refund_minor FROM refunds GROUP BY order_id
), lines AS (
  SELECT e.*, e.quantity * e.unit_price_minor * (10000 - e.discount_bps) AS gross_x1e4, COALESCE(r.refund_minor, 0) AS refund_minor
  FROM elig e LEFT JOIN ref r ON r.order_id = e.order_id
)"""


def net_revenue_sql(group_cols: list[str], where: str = "1=1", extra_select: str = "") -> str:
    """Net revenue USD grouped by `group_cols` (subset of region, quarter, month, segment, category, channel)."""
    g = ", ".join(group_cols)
    g_a = ", ".join(f"a.{c}" for c in group_cols)
    sel = f"{g_a}, " if group_cols else ""
    return (BASE_CTE + f""", agg AS (
  SELECT {g + ', ' if g else ''}quarter AS fxq, currency, SUM(gross_x1e4) AS g, SUM(refund_minor) AS rf, COUNT(*) AS n
  FROM lines WHERE {where} GROUP BY {g + ', ' if g else ''}quarter, currency
)
SELECT {sel}ROUND(SUM((a.g / 1000000.0 - a.rf / 100.0) * CAST(f.usd_per_unit AS REAL)), 2) AS net_revenue_usd,
  SUM(a.n) AS eligible_orders, SUM(CASE WHEN f.usd_per_unit IS NULL THEN a.n ELSE 0 END) AS missing_fx_orders{extra_select}
FROM agg a LEFT JOIN fx_rates f ON f.currency = a.currency AND f.quarter = a.fxq
{('GROUP BY ' + g_a) if group_cols else ''}{(' ORDER BY ' + g_a) if group_cols else ''}""")


PROMPT_RECIPE = (
    "Canonical metric semantics for the bundled sales dataset (from Metric Definitions v2 and the orders data dictionary):\n"
    "- orders has NO region column; region comes from customers.region_id (NULL => 'UNKNOWN', excluded from rankings).\n"
    "- Deduplicate by order_id keeping MIN(row_id). Normalise order_date: values like MM/DD/YYYY must be converted to ISO.\n"
    "- Eligible = status='completed' AND is_test=0. Quarter = calendar quarter of the normalised date, formatted 'YYYY-Qn'.\n"
    "- Gross (minor units x 1e4) = quantity*unit_price_minor*(10000-discount_bps). Refunds: SUM per order_id BEFORE joining.\n"
    "- Net revenue USD = SUM over currency-quarter of (gross_x1e4/1e6 - refund_minor/100) * fx_rates.usd_per_unit (quarter of order).\n"
    "- Report missing FX separately; never treat as 1. Fixture last quarter = 2026-Q3, previous = 2026-Q2.\n"
    "Reusable CTE prefix (append ', agg AS (...) SELECT ...' after it):\n" + BASE_CTE + "\n"
    "Example (net revenue by region for two quarters):\n" + net_revenue_sql(["region", "quarter"], "quarter IN ('2026-Q2','2026-Q3')")
)
