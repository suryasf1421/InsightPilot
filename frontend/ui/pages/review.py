"""Approve or reject a report draft (FR-A17..A21, mock screen 7)."""
from __future__ import annotations

import streamlit as st

from ui.client import ApiErr, api, rid
from ui.components.shell import badge, esc, fmt_bytes, fmt_int, kv_rows, md, safe_get, show_error, topbar

ss = st.session_state
run_id = st.query_params.get("run")
if not run_id:
    pend = (safe_get("/approvals", {"items": []}, limit=1) or {}).get("items", [])
    run_id = pend[0]["run_id"] if pend else None
if not run_id:
    topbar([("Approvals", "approvals")])
    st.info("No reports are waiting for approval.")
    st.stop()

summary = safe_get(f"/runs/{run_id}") or {}
disp = summary.get("display_id", run_id[:8])
topbar([("Approvals", "approvals"), (disp, None)])
try:
    rv = api().get(f"/approvals/{run_id}")
except ApiErr as e:
    show_error(e)
    st.stop()

status = rv.get("status")
pending = rv.get("review_available") and not rv.get("decision")
label = "Partial report · awaiting approval" if rv.get("partial") and pending else ("Awaiting approval" if pending else status)
md(f'<div style="display:flex;align-items:center;gap:1rem"><span class="ip-title">Approve report · <span class="ip-mono">{esc(disp)}</span></span>'
   f'{badge("Awaiting approval" if pending else status, label)}</div>')
md('<div class="ip-sub">Nothing is saved until you approve.</div>')

left, right = st.columns([1.6, 1.15], gap="medium")
with left:
    with st.container(border=True, key="preview_card"):
        md('<div class="ip-cardtitle">Report preview</div>')
        with st.container(height=640, border=False):
            st.markdown(rv.get("markdown") or "_No draft available._")  # untrusted text: rendered without HTML

with right:
    with st.container(border=True, key="written_card"):
        md('<div class="ip-cardtitle">What will be written</div>')
        v = rv.get("verified") or {}
        u = v.get("usage") or {}
        sha = rv.get("sha256") or ""
        okc = '<span class="ip-ico ok" style="margin-right:.5rem">✓</span>'
        warnc = '<span style="color:var(--ip-warning);margin-right:.5rem">⚑</span>'
        nv, nt = v.get("numbers_verified", 0), v.get("numbers_total", 0)
        warns = rv.get("warnings") or []
        wtxt = f'{warnc}{len(warns)}' + "".join(f'<div class="ip-sub" style="font-family:IBM Plex Sans;font-size:.92rem;margin:.2rem 0 0 0">{esc(w)}</div>' for w in warns)
        est = " est." if u.get("estimate") else ""
        md(kv_rows([
            ("File", esc(rv.get("path") or "")),
            ("Size", fmt_bytes(rv.get("size_bytes"))),
            ("SHA-256", f'<span title="{esc(sha)}">{esc(sha[:4])}…{esc(sha[-4:])}</span>'),
            ("Numbers verified", f'{okc if nv == nt else warnc}{nv} of {nt}'),
            ("Citations", f'{okc}{v.get("citations", 0)} sources' + (f' · {v.get("dropped")} dropped' if v.get("dropped") else "")),
            ("Warnings", wtxt if warns else "0"),
            ("Tokens used", f'{fmt_int(u.get("actual") or u.get("total_accounted"))}{est} of {fmt_int(u.get("budget"))}'),
        ]))
        st.write("")
        if pending:
            a1, a2 = st.columns([1, 1.6], vertical_alignment="center")
            a1.markdown("**Approver**")
            approver = a2.text_input("Approver", value=ss.get("approver", "lead"), max_chars=80, label_visibility="collapsed")
            ss.setdefault("rv_rid", {})
            req = ss.rv_rid.setdefault(f"{run_id}:{rv['draft_version']}", rid())

            def decide(decision: str) -> None:
                if not approver.strip():
                    ss.rv_err = ApiErr("VALIDATION_ERROR", "Enter the approver name.")
                    return
                ss.approver = approver.strip()
                try:
                    ss.rv_result = api().post("/approve", {"run_id": run_id, "draft_version": rv["draft_version"], "sha256": sha,
                                                           "approver": approver.strip(), "decision": decision}, request_id=req if decision == "approve" else None)
                except ApiErr as e:
                    ss.rv_err = e

            st.button("Approve and save", type="primary", use_container_width=True, on_click=decide, args=("approve",), key="approve")
            if st.button("Reject", use_container_width=True, key="reject"):
                ss.rv_confirm = True
            if ss.get("rv_confirm"):
                st.warning("Reject this draft? No file will be written.")
                c1, c2 = st.columns(2)
                if c1.button("Cancel", use_container_width=True):
                    ss.rv_confirm = False
                    st.rerun()
                if c2.button("Confirm reject", use_container_width=True, key="reject_confirm", on_click=decide, args=("reject",)):
                    ss.rv_confirm = False
        else:
            dec = rv.get("decision") or {}
            md(f'<div class="ip-sub">Decision: <b>{esc(dec.get("decision", status or "—"))}</b> by {esc(dec.get("approver", "—"))}</div>')
            if status == "Write failed":
                if st.button("Retry write", type="primary", use_container_width=True):
                    try:
                        api().post(f"/runs/{run_id}/retry-write", {"draft_version": rv["draft_version"]})
                        st.rerun()
                    except ApiErr as e:
                        show_error(e)
            if status == "Completed":
                if st.button("Open report", type="primary", use_container_width=True):
                    st.switch_page(ss["_pages"]["report"], query_params={"run": run_id})

if ss.get("rv_err"):
    show_error(ss.pop("rv_err"))
if ss.get("rv_result"):
    r = ss.pop("rv_result")
    if r.get("decision") == "approve" and r.get("write_status") == "written":
        st.switch_page(ss["_pages"]["report"], query_params={"run": run_id})
    elif r.get("decision") == "approve":
        st.error(f"Approved, but the report could not be written ({r.get('error') or r.get('write_status')}). Use Retry write.")
    else:
        st.info("Draft rejected. No file was written.")
