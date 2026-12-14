"""Live run view (FR-A05..A15, FR-UI-05, mock screen 5)."""
from __future__ import annotations

from datetime import datetime

import streamlit as st

from ui.client import ApiErr, api
from ui.components.shell import badge, esc, fmt_clock, fmt_int, md, now_utc, safe_get, show_error, topbar

ss = st.session_state
run_id = st.query_params.get("run")
if not run_id:
    latest = (safe_get("/runs", {"items": []}, limit=1) or {}).get("items", [])
    run_id = latest[0]["run_id"] if latest else None
if not run_id:
    topbar([("Runs", "runs")])
    st.info("No runs yet. Start one from New analysis.")
    st.stop()

first = safe_get(f"/runs/{run_id}")
topbar([("Runs", "runs"), (first["display_id"] if first else run_id[:8], None)])
if not first:
    st.error("Run not found.")
    st.stop()


def _act(path: str, ok: str) -> None:
    try:
        api().post(path)
        st.toast(ok)
    except ApiErr as e:
        ss.run_err = e


def meter(label: str, value: str, frac: float, mark: float | None = None, mark_text: str = "") -> str:
    frac = max(0.0, min(1.0, frac))
    mk = f'<div class="mark" style="left:{mark * 100:.1f}%"></div>' if mark else ""
    mt = f'<div class="ip-marktext" style="left:calc({mark * 100:.1f}% - 2.2rem); top:.35rem">{esc(mark_text)}</div>' if mark else ""
    return (f'<div class="ip-meterbox"><div class="ip-meterlabel"><b>{esc(label)}</b>{value}</div>'
            f'<div class="ip-meter"><div class="fill" style="width:{frac * 100:.1f}%"></div>{mk}</div>{mt}</div>')


ICON = {"ok": ('ok', "✓"), "error": ("err", "✕"), "blocked": ("err", "✕"), "fixed": ("fix", "↻"), "running": ("run", ""), "warning": ("warn", "!")}


def step_row(t: dict, running_last: bool) -> str:
    status = t.get("status", "ok")
    if (t.get("summary") or "").startswith("Self-corrected"):
        status = "fixed"
    if running_last:
        status = "running"
    cls, ch = ICON.get(status, ("ok", "✓"))
    dur = "" if running_last else f'{(t.get("duration_ms") or 0) / 1000:.1f} s'
    inner = (f'<span class="ip-ico {cls}">{ch}</span><span class="name">{t["n"]}. {esc(t.get("tool") or t.get("node"))}</span>'
             f'<span class="tool">tool: {esc(t.get("tool_label") or "")}</span><span class="sum">{esc(t.get("summary") or "")}</span><span class="dur">{dur}</span>')
    if t.get("detail"):
        open_attr = " open" if status == "error" else ""
        return (f'<details class="ip-stepd"{open_attr}><summary class="ip-step">{inner}</summary>'
                f'<div class="ip-sql">{esc(t["detail"]).replace(chr(10), "&#10;")}</div></details>')
    return f'<div class="ip-step">{inner}</div>'


@st.fragment(run_every=2 if first["status"] in ("Running", "Queued", "Stopping") else None)
def live() -> None:
    d = safe_get(f"/runs/{run_id}") or first
    running = d["status"] in ("Running", "Queued", "Stopping")
    h1, h2 = st.columns([5, 1.6], vertical_alignment="top")
    with h1:
        md(f'<div style="display:flex;align-items:center;gap:1rem"><span class="ip-title ip-mono">{esc(d["display_id"])}</span>{badge(d["status"])}</div>')
        md(f'<div class="ip-sub">{esc(d["objective"])}</div>')
    with h2:
        if running:
            if ss.get("confirm_stop") == run_id:
                st.warning("Stop this run? It finishes the current step and offers a partial report for review.")
                c1, c2 = st.columns(2)
                c1.button("Keep running", use_container_width=True, on_click=lambda: ss.pop("confirm_stop", None))
                c2.button("Stop run", type="primary", use_container_width=True, key="stop_confirm", on_click=_act,
                          args=(f"/runs/{run_id}/stop", "Stop requested. The run finishes its current step, then writes a partial report."))
            else:
                st.button("Stop run", use_container_width=True, disabled=d.get("stop_requested"),
                          on_click=lambda: ss.__setitem__("confirm_stop", run_id))
        elif d["status"] == "Awaiting approval":
            if st.button("Review report", type="primary", use_container_width=True):
                st.switch_page(ss["_pages"]["review"], query_params={"run": run_id})
        elif d.get("report_available"):
            if st.button("View report", type="primary", use_container_width=True):
                st.switch_page(ss["_pages"]["report"], query_params={"run": run_id})
        if d.get("resumable"):
            st.button("Resume run", use_container_width=True, on_click=_act, args=(f"/runs/{run_id}/resume", "Resuming from the last checkpoint."))
        if not running:
            if st.button("View trace", use_container_width=True, icon=":material/format_list_bulleted:"):
                st.switch_page(ss["_pages"]["traces"], query_params={"run": run_id})

    lim = d.get("limits", {})
    use = d.get("usage", {})
    budget = lim.get("token_budget") or use.get("budget") or 60000
    tokens = (use.get("total_accounted") or 0) + (use.get("reserved_tokens") or 0)
    el = d.get("elapsed_ms") or 0
    if d["status"] == "Running" and d.get("started_at"):
        el = (now_utc() - datetime.fromisoformat(d["started_at"].replace("Z", "+00:00"))).total_seconds() * 1000
    timeout = lim.get("timeout_s", 600)
    m1, m2, m3 = st.columns(3, gap="large")
    m1.markdown(meter("Steps", f'{d.get("steps_used", 0)} / {d.get("max_steps", 15)}', d.get("steps_used", 0) / max(1, d.get("max_steps", 15))), unsafe_allow_html=True)
    est = " est." if use.get("estimate") else ""
    m2.markdown(meter("Tokens", f"{fmt_int(tokens)} / {fmt_int(budget)}{est}", tokens / budget, 0.85, "summarise"), unsafe_allow_html=True)
    m3.markdown(meter("Elapsed", f"{fmt_clock(el)} / {fmt_clock(timeout * 1000)}", el / (timeout * 1000)), unsafe_allow_html=True)
    st.write("")

    if d.get("error"):
        st.error(f"Run error: {d['error']}")
    if d.get("stop_reason") and d["status"] != "Completed":
        md(f'<div class="ip-callout warn"><span class="ic">⚑</span><div>Stopped: <b>{esc(d["stop_reason"])}</b>. '
           f'{"A partial report is waiting for review." if d.get("review_available") else ""}</div></div>')

    left, right = st.columns([2.05, 1], gap="medium")
    with left:
        with st.container(border=True, key="steps_card"):
            md('<div class="ip-cardtitle">Steps</div>')
            tl = d.get("timeline", [])
            rows = [step_row(t, running and i == len(tl) - 1 and t.get("status") == "running") for i, t in enumerate(tl)]
            if running and (not tl or tl[-1].get("status") != "running"):
                rows.append(f'<div class="ip-step"><span class="ip-ico run"></span><span class="name">{len(tl) + 1}. …</span>'
                            f'<span class="tool">tool: —</span><span class="sum">Working…</span><span class="dur"></span></div>')
            md('<div class="ip-steps">' + ("".join(rows) or '<div class="ip-sub">Waiting for the first step…</div>') + "</div>")
    with right:
        with st.container(border=True, key="scratch_card"):
            md('<div class="ip-cardtitle">Scratchpad</div>')
            sp = d.get("scratchpad", [])
            out = []
            for s in sp:
                if s.get("kind") == "warning":
                    out.append(f'<div class="ip-callout warn"><span class="ic">⚑</span><div>{esc(s["text"])}</div></div>')
                else:
                    out.append(f'<div class="ip-scratch">{esc(s["text"])}</div>')
            md("".join(out) or '<div class="ip-sub">Observations appear here as the agent works.</div>')
    if not running and ss.get("_run_was_running"):
        ss._run_was_running = False
        st.rerun(scope="app")
    ss._run_was_running = running


live()
if ss.get("run_err"):
    show_error(ss.pop("run_err"))
