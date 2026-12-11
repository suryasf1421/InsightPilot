"""Saved report view (FR-A22, mock screens 8 light / 9 dark)."""
from __future__ import annotations

import re

import streamlit as st

from ui.client import ApiErr, api
from ui.components.shell import badge, chunk_dialog, esc, md, safe_get, show_error, topbar

ss = st.session_state
run_id = st.query_params.get("run")
if not run_id:
    done = (safe_get("/runs", {"items": []}, status="completed", limit=1) or {}).get("items", [])
    run_id = done[0]["run_id"] if done else None
if not run_id:
    topbar([("Runs", "runs"), ("Report", None)])
    st.info("No saved reports yet. Approve a draft to save one.")
    st.stop()

try:
    rep = api().get(f"/runs/{run_id}/report")
except ApiErr as e:
    topbar([("Runs", "runs"), ("Report", None)])
    show_error(e)
    st.stop()
run = rep.get("run") or {}
disp = run.get("display_id", run_id[:8])
topbar([("Runs", "runs"), (disp, f"run?run={run_id}"), ("Report", None)])

text = rep.get("markdown") or ""
saved = rep.get("saved")
lines = text.splitlines()
title = next((ln[2:].strip() for ln in lines if ln.startswith("# ")), "Report")
sections: list[tuple[str, str]] = []
cur, buf = None, []
for ln in lines:
    if ln.startswith("## "):
        if cur:
            sections.append((cur, "\n".join(buf).strip()))
        cur, buf = ln[3:].strip(), []
    elif cur:
        buf.append(ln)
if cur:
    sections.append((cur, "\n".join(buf).strip()))

dec = rep.get("decision") or {}
status = run.get("status") or rep.get("status")
h1, h2 = st.columns([2.0, 1.65], vertical_alignment="top")
with h1:
    md(f'<div style="display:flex;align-items:center;gap:1rem;flex-wrap:wrap"><span class="ip-title">{esc(title)}</span>'
       f'{badge(status if saved else "Awaiting approval", status if saved else "Draft · not saved")}</div>')
    meta = [disp]
    if dec.get("approver"):
        meta.append(f"approved by {dec['approver']}")
    meta += [run.get("model", ""), f'{run.get("model_calls", 0)} LLM calls', f'{run.get("tool_calls", 0)} tool calls']
    md('<div class="ip-sub">' + " · ".join(esc(m) for m in meta if m) + "</div>")
with h2:
    b1, b2, b3 = st.columns([1.3, 1.1, 1.0])
    with b1:
        with st.popover("Copy Markdown", icon=":material/content_copy:", use_container_width=True):
            st.caption("Use the copy icon at the top right of the block.")
            st.code(text, language="markdown", height=320)
    with b2:
        md_bytes = text.encode("utf-8")
        st.download_button("Download .md", md_bytes, file_name=f"{run_id}.md", mime="text/markdown", icon=":material/download:",
                           use_container_width=True, disabled=not saved)
    with b3:
        if st.button("View trace", icon=":material/format_list_bulleted:", use_container_width=True):
            st.switch_page(ss["_pages"]["traces"], query_params={"run": run_id})
if rep.get("partial"):
    md(f'<div class="ip-callout warn"><span class="ic">⚑</span><div><b>Partial report.</b> The run stopped early '
       f'(<span class="ip-mono">{esc(run.get("stop_reason") or rep.get("stop_reason") or "stopped")}</span>); only verified findings are included.</div></div>')
if saved and rep.get("saved_sha256"):
    st.caption(f"Saved file sha256 {rep['saved_sha256']} · identical to the approved draft: {'yes' if rep['saved_sha256'] == rep.get('sha256') else 'NO'}")


def slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")


def mark(body: str) -> str:
    # colour evidence markers ([S1] [C2] [D1]) with the theme's primary colour, outside code fences
    out, fence = [], False
    for ln in body.splitlines():
        if ln.startswith("```"):
            fence = not fence
        elif not fence:
            ln = re.sub(r"(?<![\\`])\[([SCD]\d+)\]", r":primary[**[\1]**]", ln)
        out.append(ln)
    return "\n".join(out)


nav, content = st.columns([1, 4.3], gap="small")
with nav:
    with st.container(border=True, key="report_nav"):
        links = "".join(f'<a class="ip-toc{" active" if i == 0 else ""}" href="#{slug(s)}" target="_self">{esc(s)}</a>' for i, (s, _) in enumerate(sections))
        md(f'<div class="ip-tocwrap">{links}</div>')
with content:
    with st.container(border=True, key="report_body"):
        for i, (sec, body) in enumerate(sections):
            if i:
                st.divider()
            st.markdown(f"### {sec}", help=None)
            st.markdown(mark(body))
            if sec == "Sources":
                refs = re.findall(r"\*\*\[(D[\d.]+)\]\*\*.*?chunk `([^`]+::\d+)` \(generation (\d+)\)", body)
                if refs:
                    cols = st.columns(min(len(refs), 6))
                    for j, (ref, cid, gen) in enumerate(refs):
                        if cols[j % len(cols)].button(f"Open [{ref}]", key=f"src_{j}", type="tertiary"):
                            chunk_dialog(cid, int(gen))
