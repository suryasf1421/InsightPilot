"""Pending approvals list (FR-A17)."""
from __future__ import annotations


from ui.components.shell import badge, esc, fmt_bytes, fmt_time, header, md, safe_get, topbar

topbar([("Approvals", None)])
res = safe_get("/approvals", {"items": [], "total": 0}, limit=100) or {}
items = res.get("items", [])
header("Approvals", f"{res.get('total', 0)} report(s) waiting for review · nothing is saved until you approve.")

rows = []
for a in items:
    kind = "Partial" if a.get("partial") else "Awaiting approval"
    rows.append(f'<tr><td class="ip-mono"><a class="ip-rowlink" href="./run?run={a["run_id"]}" target="_self">{esc(a["display_id"])}</a></td>'
                f'<td>{esc(a["objective"])}</td><td>{badge(kind, "Partial report" if a.get("partial") else "Awaiting approval")}</td>'
                f'<td class="num">v{a["draft_version"]}</td><td class="num">{fmt_bytes(a.get("size_bytes"))}</td><td class="num">{a.get("warning_count", 0)}</td>'
                f'<td class="num">{fmt_time(a.get("created_at"))}</td><td><a class="ip-link" href="./review?run={a["run_id"]}" target="_self">Review</a></td></tr>')
md('<div class="ip-tablewrap"><table class="ip-table"><thead><tr><th>Run</th><th>Objective</th><th>Status</th><th class="num">Draft</th>'
   '<th class="num">Size</th><th class="num">Warnings</th><th class="num">Created</th><th></th></tr></thead><tbody>' + "".join(rows) +
   ('' if rows else '<tr><td colspan="8">No reports are waiting for approval.</td></tr>') + "</tbody></table></div>")
