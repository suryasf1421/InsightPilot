"""Run trace viewer (FR-O01..O06, mock screen 11)."""
from __future__ import annotations

import streamlit as st

from ui.components.shell import esc, fmt_int, json_pretty, md, safe_get, topbar

ss = st.session_state
TYPES = ["llm_call", "tool_call", "guard_block", "injection_flag", "approval_decision", "verification", "embedding_call", "graph", "error"]
COLOR = {"llm_call": "var(--ip-teal)", "embedding_call": "var(--ip-running)", "tool_call": "var(--ip-grey)", "guard_block": "var(--ip-warning)", "injection_flag": "var(--ip-warning)",
         "approval_decision": "var(--ip-success)", "error": "var(--ip-error)"}

runs = (safe_get("/runs", {"items": []}, limit=100) or {}).get("items", [])
qrun = st.query_params.get("run")
ids = [r["run_id"] for r in runs]
if qrun and qrun not in ids:
    ids.insert(0, qrun)
disp = {r["run_id"]: r["display_id"] for r in runs}
if not ids:
    topbar([("Traces", None)])
    st.info("No runs yet. Traces appear here once an analysis has run.")
    st.stop()
if ss.get("tr_run") not in ids:
    ss.tr_run = qrun or ids[0]
run_id = ss.tr_run
topbar([("Traces", None)])

base = safe_get(f"/runs/{run_id}/trace", {}, limit=1) or {}
counts = base.get("counts", {})
guard_n = counts.get("guard_block", 0) + counts.get("injection_flag", 0)
h1, h2 = st.columns([4, 1.1], vertical_alignment="top")
with h1:
    md(f'<div class="ip-title">Trace · <span class="ip-mono">{esc(disp.get(run_id, run_id[:8]))}</span></div>')
    md(f'<div class="ip-sub">{base.get("all_total", 0)} events · {counts.get("llm_call", 0)} LLM calls · {counts.get("embedding_call", 0)} embedding calls · '
       f'{counts.get("tool_call", 0)} tool calls · {guard_n} guard events</div>')
with h2:
    jsonl = safe_get(f"/runs/{run_id}/trace", b"", format="jsonl")
    st.download_button("Download JSONL", jsonl if isinstance(jsonl, (bytes, bytearray)) else b"", file_name=f"{run_id}.jsonl",
                       mime="application/x-ndjson", icon=":material/download:", use_container_width=True)

f1, f2, f3 = st.columns([0.9, 4.2, 1.3], vertical_alignment="center")
with f1:
    pick = st.selectbox("Run", ids, index=ids.index(run_id), format_func=lambda x: disp.get(x, x[:8]), label_visibility="collapsed")
    if pick != run_id:
        ss.tr_run, ss.tr_sel, ss.tr_page = pick, None, 0
        st.query_params["run"] = pick
        st.rerun()
with f2:
    shown = ["llm_call", "embedding_call", "tool_call", "guard_block", "injection_flag", "approval_decision", "error"]
    sel = st.pills("Event types", shown, selection_mode="multi", default=None, key="tr_types", label_visibility="collapsed")
with f3:
    q = st.text_input("Search events", placeholder="Search events", icon=":material/search:", label_visibility="collapsed", key="tr_q")

# timeline (all events, coloured by type)
ticks = base.get("ticks", [])
span = max(1, base.get("span_ms") or 1)
marks = []
for seq, ms, et in ticks:
    if sel and et not in sel:
        continue
    if et not in COLOR and et != "tool_call":
        continue
    x = 2 + 96 * ms / span
    marks.append(f'<line x1="{x:.2f}%" x2="{x:.2f}%" y1="18" y2="44" stroke="{COLOR.get(et, "var(--ip-grey)")}" stroke-width="3"><title>#{seq} {et} @ {ms} ms</title></line>')
axis = "".join(f'<line x1="{2 + 96 * i / 8:.2f}%" x2="{2 + 96 * i / 8:.2f}%" y1="44" y2="50" stroke="var(--ip-border)"/>'
               f'<text x="{2 + 96 * i / 8:.2f}%" y="68" text-anchor="middle" fill="var(--ip-muted)" font-size="13">{(span * i / 8) / 1000:.2f}s</text>' for i in range(9))
md(f'<div class="ip-card"><svg width="100%" height="78"><line x1="2%" x2="98%" y1="44" y2="44" stroke="var(--ip-border)" stroke-width="2"/>{axis}{"".join(marks)}</svg>'
   '<div class="ip-legend">Teal = LLM call · Blue = embedding call · Grey = tool call · Amber = injection flag / guard event · Green = approval decision · Red = error</div></div>')
st.write("")

PAGE = 12
ss.setdefault("tr_page", 0)
key = (run_id, tuple(sel or []), q)
if ss.get("tr_key") != key:
    ss.tr_key, ss.tr_page, ss.tr_sel = key, 0, None
etype = ",".join(sel) if sel else None
res = safe_get(f"/runs/{run_id}/trace", {"items": [], "total": 0}, event_type=etype, search=q or None, offset=ss.tr_page * PAGE, limit=PAGE) or {}
items = res.get("items", [])

left, right = st.columns([1.55, 1], gap="medium")
with left:
    with st.container(border=True, key="tr_table"):
        rows = []
        for e in items:
            u = e.get("usage") or {}
            tok = f'{fmt_int(u.get("prompt_tokens"))} + {fmt_int(u.get("completion_tokens"))}' if u.get("prompt_tokens") is not None else "—"
            lat = f'{e["latency_ms"] / 1000:.1f} s' if e.get("latency_ms") is not None else "—"
            rows.append({"#": e["seq"], "Time": f'{e["elapsed_ms"] // 60000}:{(e["elapsed_ms"] // 1000) % 60:02d}.{e["elapsed_ms"] % 1000:03d}',
                         "Node": e["node"], "Event": e["event_type"], "Detail": (e.get("detail") or "")[:60], "Tokens (est.)": tok, "Latency": lat})
        if rows:
            ev = st.dataframe(rows, hide_index=True, use_container_width=True, on_select="rerun", selection_mode="single-row", key=f"tr_df_{ss.tr_page}",
                              height=min(38 + 35 * len(rows), 470),
                              column_config={"#": st.column_config.NumberColumn(width="small"), "Detail": st.column_config.TextColumn(width="large")})
            chosen = ev.selection.rows if ev and ev.selection else []
            if chosen:
                ss.tr_sel = items[chosen[0]]["seq"]
        else:
            st.caption("No events match these filters.")
        p1, p2, p3 = st.columns([3, 1, 1], vertical_alignment="center")
        p1.caption(f"Showing {len(items)} of {res.get('total', 0)}")
        if p2.button("Previous", disabled=ss.tr_page == 0, use_container_width=True, key="tr_prev"):
            ss.tr_page -= 1
            st.rerun()
        if p3.button("Next", disabled=(ss.tr_page + 1) * PAGE >= res.get("total", 0), use_container_width=True, key="tr_next"):
            ss.tr_page += 1
            st.rerun()
with right:
    with st.container(border=True, key="tr_event"):
        e = next((x for x in items if x["seq"] == ss.get("tr_sel")), None)
        if e is None:
            e = next((x for x in items if x["event_type"] in ("injection_flag", "guard_block")), items[0] if items else None)
        if e:
            md(f'<div class="ip-cardtitle">Event {e["seq"]}</div>')
            st.code(json_pretty(e), language="json", height=430)  # payload is already redacted server-side
        else:
            md('<div class="ip-sub">Select an event to see its JSON.</div>')
