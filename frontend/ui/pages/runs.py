"""Runs list (FR-A16, mock screen 6)."""
from __future__ import annotations

import streamlit as st

from ui.components.shell import dot_status, esc, fmt_int, fmt_time, header, md, safe_get, topbar

topbar([("Runs", None)])
ss = st.session_state
ss.setdefault("runs_page", 0)
PAGE = 6
FILTERS = {"All": None, "Queued": "queued", "Running": "running", "Awaiting approval": "awaiting_approval", "Completed": "completed", "Stopped": "stopped"}

counts = (safe_get("/runs", {}, limit=1) or {}).get("counts", {})
h1, h2 = st.columns([4, 1], vertical_alignment="top")
with h1:
    header("Runs", f'{counts.get("all", 0)} runs · {counts.get("completed", 0)} completed · {counts.get("awaiting_approval", 0)} awaiting approval · '
                   f'{counts.get("stopped", 0)} stopped')
with h2:
    if st.button("New analysis", type="primary", use_container_width=True):
        st.switch_page(ss["_pages"]["new"])

c1, c2 = st.columns([2, 1.5], vertical_alignment="center")
with c1:
    sel = st.segmented_control("Status", list(FILTERS), default="All", key="runs_filter", label_visibility="collapsed") or "All"
with c2:
    q = st.text_input("Search objectives", placeholder="Search objectives", label_visibility="collapsed", icon=":material/search:", key="runs_q")
if ss.get("runs_key") != (sel, q):
    ss.runs_key, ss.runs_page = (sel, q), 0


@st.fragment(run_every=3)
def table() -> None:
    res = safe_get("/runs", {"items": [], "total": 0}, status=FILTERS[sel], search=q or None, offset=ss.runs_page * PAGE, limit=PAGE) or {}
    items, total = res.get("items", []), res.get("total", 0)
    rows = []
    for r in items:
        obj = r["objective"]
        short = obj if len(obj) <= 52 else obj[:50] + "…"
        action = ""
        if r.get("review_available"):
            action = f'<a href="./review?run={r["run_id"]}" target="_self" class="ip-link">Review</a>'
        elif r.get("report_available") or r["status"] == "Completed":
            action = f'<a href="./report?run={r["run_id"]}" target="_self" class="ip-link">Report</a>'
        rows.append(f'<tr><td class="ip-mono"><a href="./run?run={r["run_id"]}" target="_self" class="ip-rowlink">{esc(r["display_id"])}</a></td>'
                    f'<td title="{esc(obj)}">{esc(short)}</td><td>{dot_status(r["status"])}</td><td>{esc(r.get("stop_reason") or ("completed" if r["status"] == "Completed" else "—"))}</td>'
                    f'<td class="num">{r.get("steps_used", 0)}</td><td class="num">{fmt_int((r.get("usage") or {}).get("total_accounted", 0))}</td>'
                    f'<td class="num">{fmt_time(r.get("started_at"))}</td><td>{action}</td></tr>')
    md('<div class="ip-tablewrap"><table class="ip-table"><thead><tr><th>Run</th><th>Objective</th><th>Status</th><th>Stop reason</th>'
       '<th class="num">Steps</th><th class="num">Tokens (est.)</th><th class="num">Started</th><th></th></tr></thead><tbody>' + "".join(rows) +
       ('' if rows else '<tr><td colspan="8">No runs yet. Start one from New analysis.</td></tr>') + '</tbody></table></div>')
    p1, _, p2, p3 = st.columns([3, 3, 0.8, 0.7], vertical_alignment="center")
    with p1:
        md(f'<div class="ip-sub" style="margin:.6rem 0">Showing {len(items)} of {total}</div>')
    with p2:
        if st.button("Previous", disabled=ss.runs_page == 0, use_container_width=True, key="runs_prev"):
            ss.runs_page -= 1
            st.rerun()
    with p3:
        if st.button("Next", disabled=(ss.runs_page + 1) * PAGE >= total, use_container_width=True, key="runs_next"):
            ss.runs_page += 1
            st.rerun()


table()
