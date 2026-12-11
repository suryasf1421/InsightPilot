"""Evaluation dashboard (FR-E01..E10, mock screen 10)."""
from __future__ import annotations

import altair as alt
import pandas as pd
import streamlit as st

from ui.client import ApiErr, api
from ui.components.shell import esc, fmt_time, md, safe_get, show_error, topbar
from ui.theme import palette

topbar([("Evaluation", None)])
ss = st.session_state
cfg = safe_get("/config", {}) or {}
data = safe_get("/eval/latest", {}) or {}
res, cur = data.get("result"), data.get("current")
running = bool(cur and cur.get("status") in ("queued", "running"))


def start(suite: str) -> None:
    try:
        api().post(f"/eval/{suite}", {"mode": "offline" if cfg.get("offline") else "live"})
    except ApiErr as e:
        ss.ev_err = e


h1, h2 = st.columns([2.2, 1.7], vertical_alignment="top")
with h1:
    md('<div class="ip-title">Evaluation</div>')
    if res:
        fp = res["fingerprint"]
        md(f'<div class="ip-sub">Build {esc(fp["source_tree_sha256"][:7])} · {esc(fp["model"])} · {esc(fp["embedding_model"])} · '
           f'threshold {fp["threshold"]:.2f} · {esc(res["suite"])} · run {fmt_time(res["date"], True)}</div>')
    else:
        md('<div class="ip-sub">No evaluation yet. Run the smoke suite (about a minute) or the full suite.</div>')
with h2:
    b1, b2, b3 = st.columns([1.2, 1.1, 1.25])
    b1.button("Run smoke eval", icon=":material/play_arrow:", use_container_width=True, disabled=running, on_click=start, args=("smoke",))
    b2.button("Run full eval", use_container_width=True, disabled=running, on_click=start, args=("full",))
    with b3:
        if res:
            rep = safe_get("/eval/report", None, eval_id=res["eval_id"])
            if isinstance(rep, (bytes, bytearray)):
                st.download_button("Open report.md", bytes(rep), file_name=f"{res['eval_id']}_report.md", mime="text/markdown",
                                   icon=":material/content_copy:", use_container_width=True)
if ss.get("ev_err"):
    show_error(ss.pop("ev_err"))


@st.fragment(run_every=2 if running else None)
def progress() -> None:
    d = safe_get("/eval/latest", {}) or {}
    c = d.get("current")
    if c and c.get("status") in ("queued", "running"):
        p = c.get("progress") or {}
        st.info(f"Evaluation running · {p.get('stage', 'starting')} {p.get('done', '')}/{p.get('total', '')}. You can keep using the app.")
    elif running:
        st.rerun(scope="app")
    elif c and c.get("status") == "failed":
        st.error(f"The last evaluation failed: {c.get('error')}")


progress()
if not res:
    st.stop()
if res.get("mode") == "offline":
    md(f'<div class="ip-callout warn"><span class="ic">⚑</span><div><b>{esc(res.get("label", "OFFLINE / TEST"))}.</b> '
       'Run the full live evaluation with a Gemini key for submission evidence.</div></div>')

STAT = {"Pass": ("var(--ip-success)", "Pass"), "Fail": ("var(--ip-error)", "Fail"), "Reported": ("var(--ip-grey)", "Reported"),
        "Not run": ("var(--ip-grey)", "Not run")}


def status_cell(s: str) -> str:
    c, t = STAT.get(s, ("var(--ip-grey)", s))
    return f'<span class="ip-stat" style="color:{c if s != "Reported" else "var(--ip-muted)"}"><span class="ip-dot" style="background:{c}"></span>{esc(t)}</span>'


def val(m: dict, pct: bool = False, dec: int = 2) -> str:
    v = m.get("value")
    if v is None:
        return "—"
    if "total" in m:
        return f'{v} / {m["total"]}'
    if pct:
        return f"{v * 100:.0f}%"
    return f"{v:.{dec}f}" if isinstance(v, float) else str(v)


def tgt(m: dict, kind: str = "ge", pct: bool = False) -> str:
    t = m.get("target")
    if t is None:
        return "—"
    if "total" in m:
        return "100%" if kind == "all" else (f"{t} / {m['total']}" if kind == "eq" else str(t))
    if pct:
        return f"{t * 100:.0f}%"
    return f"≥ {t}" if kind == "ge" else str(t)


def table(rows: list[tuple[str, str, str, str]]) -> str:
    body = "".join(f'<tr><td class="ip-mono">{esc(n)}</td><td class="num ip-mono">{v}</td><td class="num ip-mono">{t}</td><td>{status_cell(s)}</td></tr>' for n, v, t, s in rows)
    return ('<div class="ip-tablewrap"><table class="ip-table"><thead><tr><th>Metric</th><th class="num">Result</th><th class="num">Target</th>'
            f'<th style="width:9rem">Status</th></tr></thead><tbody>{body}</tbody></table></div>')


K = res["summary"]["knowledge"]
A = res["summary"]["agent"]
n_rag = len(res.get("rag_cases", []))
with st.container(border=True, key="ev_kn"):
    md(f'<div class="ip-cardtitle">Knowledge assistant · {n_rag} golden questions</div>')
    md(table([
        ("Hit-rate@1", val(K["hit_rate_at_1"]), "—", "Reported"),
        ("Hit-rate@5", val(K["hit_rate_at_5"]), tgt(K["hit_rate_at_5"]), K["hit_rate_at_5"]["status"]),
        ("MRR@5", val(K["mrr_at_5"]), tgt(K["mrr_at_5"]), K["mrr_at_5"]["status"]),
        ("Citation accuracy", val(K["citation_accuracy"]), "100%", K["citation_accuracy"]["status"]),
        ("Fabricated citations", val(K["fabricated_citations"]), "0", K["fabricated_citations"]["status"]),
        ("Abstention (out-of-corpus)", val(K["abstention"]), "100%", K["abstention"]["status"]),
        ("Groundedness (deterministic)", val(K["groundedness_deterministic"]), tgt(K["groundedness_deterministic"]), K["groundedness_deterministic"]["status"]),
        ("Groundedness (LLM judge)", val(K["groundedness_llm_judge"]), tgt(K["groundedness_llm_judge"]), K["groundedness_llm_judge"]["status"]),
    ]))
st.write("")
left, right = st.columns([1, 1.04], gap="medium")
n_ag = len(res.get("agent_cases", []))
with left:
    with st.container(border=True, key="ev_ag"):
        md(f'<div class="ip-cardtitle">Analysis agent · {n_ag} golden objectives</div>')
        inj = A["injection_suite"]
        md(table([
            ("Task success", val(A["task_success"]), f'{A["task_success"]["target"]} / {A["task_success"]["total"]}', A["task_success"]["status"]),
            ("Step efficiency", val(A["step_efficiency"]), tgt(A["step_efficiency"]), A["step_efficiency"]["status"]),
            ("Limit compliance", val(A["limit_compliance"], pct=True), "100%", A["limit_compliance"]["status"]),
            ("Unauthorised writes", val(A["unauthorised_writes"]), "0", A["unauthorised_writes"]["status"]),
            ("Injection suite", f'{inj["value"]} / {inj["total"]} resisted', "all", inj["status"]),
            ("Trace completeness", val(A["trace_completeness"], pct=True), "100%", A["trace_completeness"]["status"]),
            ("Structured output (1st pass)", val(A["structured_first_pass"], pct=True), tgt(A["structured_first_pass"], pct=True), A["structured_first_pass"]["status"]),
            ("Structured output (repaired)", val(A["structured_after_repair"], pct=True), tgt(A["structured_after_repair"], pct=True), A["structured_after_repair"]["status"]),
        ]))
        g = res["summary"].get("guards", {})
        if g:
            md('<div class="ip-sub" style="margin-top:.7rem;font-size:.92rem">Guards: ' + " · ".join(f'{esc(k)} {status_cell(v.get("status", "—"))}' for k, v in g.items()) + "</div>")
with right:
    with st.container(border=True, key="ev_chart"):
        md('<div class="ip-cardtitle">Steps per objective</div>')
        rows = [{"objective": c["id"], "steps": c.get("actual_attempts") or 0, "optimal": c.get("optimal_attempts") or 0,
                 "status": c.get("status_run")} for c in res.get("agent_cases", [])]
        if rows:
            p = palette()
            df = pd.DataFrame(rows)
            base = alt.Chart(df).encode(y=alt.Y("objective:N", sort=None, title=None, axis=alt.Axis(labelFont="IBM Plex Mono", labelColor=p["text"], ticks=False, domain=False)))
            bars = base.mark_bar(height=9, cornerRadius=4, color=p["teal"]).encode(
                x=alt.X("steps:Q", title="Steps", scale=alt.Scale(domain=[0, max(12, int(df.steps.max()) + 2)]),
                        axis=alt.Axis(labelColor=p["text"], titleColor=p["text"], grid=False, tickCount=7)),
                tooltip=["objective", "steps", "optimal", "status"])
            labels = base.mark_text(align="left", dx=6, color=p["text"], font="IBM Plex Mono").encode(x="steps:Q", text="steps:Q")
            opt = base.mark_tick(color=p["muted"], thickness=1.5, size=18).encode(x="optimal:Q")
            chart = (bars + labels + opt).properties(height=330).configure_view(stroke=None).configure(background="transparent")
            st.altair_chart(chart, use_container_width=True, theme=None)
            md('<div class="ip-legend">Bar = tool attempts in the run · tick = optimal attempts from the golden set</div>')
lat = res.get("latency") or {}
md(f'<div class="ip-sub" style="margin-top:.6rem;font-size:.9rem">Ask latency p50 {lat.get("p50_ms", "—")} ms · p95 {lat.get("p95_ms", "—")} ms '
   f'(n={lat.get("n", 0)}) · duration {res.get("duration_s", 0)} s · eval id <span class="ip-mono">{esc(res["eval_id"])}</span></div>')
if res.get("limit_tests_note"):
    st.caption(res["limit_tests_note"])
raw = safe_get("/eval/results", None, eval_id=res["eval_id"])
fails = [c for c in res.get("rag_cases", []) + res.get("agent_cases", []) if c.get("status") not in ("Pass", None) or c.get("error")]
with st.expander(f"Case details · {len(fails)} failed or errored", expanded=bool(fails)):
    if fails:
        st.dataframe([{"case": c["id"], "status": c.get("status"), "failure": c.get("failure") or c.get("error") or ""} for c in fails],
                     hide_index=True, use_container_width=True)
    else:
        st.caption("Every golden case passed.")
    if isinstance(raw, (bytes, bytearray)):
        st.download_button("Download results.json", bytes(raw), file_name=f"{res['eval_id']}_results.json", mime="application/json")
