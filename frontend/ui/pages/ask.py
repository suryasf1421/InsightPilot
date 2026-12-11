"""Ask the knowledge base (FR-K01..K12, mock screens 1-2)."""
from __future__ import annotations

import re

import streamlit as st

from ui.client import ApiErr, api
from ui.components.shell import esc, fmt_int, fmt_time, header, md, safe_get, show_error, topbar

topbar([("Knowledge", None), ("Ask", None)])
ss = st.session_state
ss.setdefault("ask_session", None)
ss.setdefault("ask_drawer", None)  # (chunk_id, generation, score)
ss.setdefault("ask_last", None)


def _ms(v) -> str:
    return f"{v / 1000:.2f} s" if v >= 1000 else f"{int(v)} ms"


def latency_line(stt: dict) -> str:
    """Response time plus where it went (rewrite / cache / retrieval / generation / verification)."""
    tm = stt.get("timings") or {}
    total = tm.get("total_ms", stt.get("elapsed_ms")) or 0
    route = stt.get("route")
    tag = {"smalltalk": "instant reply · no model, no search", "cache": "cache hit · no model call"}.get(route, "")
    parts = [f'<b>⏱ {_ms(total)}</b>']
    if tag:
        parts.append(tag)
    for key, label in (("rewrite_ms", "rewrite"), ("cache_ms", "cache lookup"), ("retrieval_ms", "retrieval"),
                       ("generation_ms", "generation"), ("verify_ms", "verification")):
        if key in tm and route != "smalltalk":
            parts.append(f"{label} {_ms(tm[key])}")
    if tm.get("embedding_cached"):
        parts.append("embedding cached")
    if stt.get("cache") == "miss":
        parts.append("cached for next time")
    return '<div class="ip-stats">' + " · ".join(parts) + "</div>"


ERR_TEXT = {"network": "Could not reach the model provider.", "timeout": "The model provider timed out.",
            "rate_limited": "The model provider is rate-limiting requests.", "server": "The model provider returned a server error.",
            "index": "The search index is not ready."}


def _new_session() -> bool:
    try:
        ss.ask_session = api().post("/sessions")["session_id"]
        ss.ask_drawer = None
        return True
    except ApiErr as e:
        ss.ask_err = e
        return False


def _pick_session() -> None:
    ss.ask_session, ss.ask_drawer = ss.ask_sess_pick, None


def _send(question: str, filters: dict, k: int) -> None:
    """Post a question to the current session (creating one if needed), then rerun so the new turns show."""
    if ss.ask_session is None and not _new_session():
        return
    with st.spinner("Searching the knowledge base…"):
        try:
            api().post("/ask", {"question": question, "session_id": ss.ask_session, "filters": filters, "k": int(k)})
        except ApiErr as e:
            ss.ask_err = e
        else:
            ss.ask_drawer = None
    st.rerun()


sessions = (safe_get("/sessions", {"items": []}, limit=50) or {}).get("items", [])
if ss.ask_session is None and sessions:
    ss.ask_session = sessions[0]["session_id"]

drawer_open = ss.ask_drawer is not None
main, side = st.columns([1.75, 1] if drawer_open else [2.55, 1], gap="large")

with main:
    box = st.container(key="askmain_dim" if drawer_open else "askmain")
    with box:
        h1, h2, h3 = st.columns([3.2, 1.6, 0.95], vertical_alignment="center")
        with h1:
            header("Ask the knowledge base")
        with h2:
            if sessions:
                ids = [s["session_id"] for s in sessions]
                if ss.ask_session and ss.ask_session not in ids:
                    ids.insert(0, ss.ask_session)
                labels = {s["session_id"]: f"{(s.get('title') or 'New session')[:40]} · {s['turn_count']} turns · {fmt_time(s.get('created_at'))}"
                          for s in sessions}
                # The picker keeps its own state; point it at the current session so "New session" and
                # quick questions are not overwritten by the previously selected one.
                ss.ask_sess_pick = ss.ask_session
                st.selectbox("Session", ids, format_func=lambda x: labels.get(x, "New session"), label_visibility="collapsed",
                             key="ask_sess_pick", on_change=_pick_session)
        with h3:
            st.button("New session", on_click=_new_session, use_container_width=True)
        md('<div class="ip-sub">Answers come only from indexed documents and cite their source.</div>')

        turns = []
        if ss.ask_session:
            sess = safe_get(f"/sessions/{ss.ask_session}")
            turns = (sess or {}).get("turns", [])

        conv = st.container(border=False, key="ask_conv")
        with conv:
            if not turns:
                md('<div class="ip-turnhead">No questions yet. Try one of these:</div>')
                for i, ex in enumerate(["How is net revenue defined?", "What is the escalation deadline for a P1 incident?",
                                        "Which channels is Analytics Suite 2.0 available through at launch?"]):
                    if st.button(ex, key=f"ask_ex_{i}", type="tertiary"):
                        _send(ex, {}, 5)
            for n, t in enumerate(turns):
                when = fmt_time(t.get("created_at"))
                if t["role"] == "user":
                    md(f'<div class="ip-turnhead"><b>You</b> · {when}</div><div class="ip-turn">{esc(t["text"])}</div>')
                    code = (t.get("stats") or {}).get("error")
                    if code:
                        md(f'<div class="ip-callout err"><span class="ic">!</span><div>Not answered. {esc(ERR_TEXT.get(code, "The request failed."))}'
                           f'<br/><span class="ip-stats">{esc(str(code))}</span></div></div>')
                        if n == len(turns) - 1 and st.button("Retry", key=f"ask_retry_{t['turn_no']}", icon=":material/refresh:"):
                            _send(t["text"], {}, 5)
                    continue
                stt = t.get("stats") or {}
                md(f'<div class="ip-turnhead"><b>InsightPilot</b> · {when}</div>')
                if stt.get("error"):
                    md(f'<div class="ip-callout err"><span class="ic">!</span><div>{esc(t["text"])}<br/><span class="ip-stats">{esc(str(stt.get("error")))}</span></div></div>')
                    continue
                if stt.get("abstained"):
                    det = stt.get("detail") or ""
                    if not det and stt.get("reason") == "low_score" and stt.get("top_score") is not None:
                        det = f"No document matched closely enough ({stt['top_score']:.2f} < {stt.get('min_score', 0):.2f})."
                    elif not det and stt.get("reason") == "no_match":
                        det = "No document matched the filters."
                    md(f'<div class="ip-abstain"><div class="t">ⓘ&nbsp; {esc(t["text"])}</div><div class="d">{esc(det)}</div></div>')
                    md(latency_line(stt))
                    continue
                body = esc(t["text"])
                body = re.sub(r"\[(\d+)\]", r'<sup class="ip-marker">[\1]</sup>', body)
                md(f'<div class="ip-turn">{body}</div>')
                if stt.get("route") == "smalltalk":
                    md(latency_line(stt))
                    continue
                use = stt.get("usage") or {}
                toks = (use.get("prompt_tokens") or 0) + (use.get("completion_tokens") or 0)
                est = " est." if use.get("estimated") else ""
                md(f'<div class="ip-stats">{stt.get("retrieved_count", 0)} chunks · top score {stt.get("top_score") or 0:.2f} · '
                   f'{fmt_int(toks)} tokens{est}</div>')
                md(latency_line(stt))
                cits = t.get("citations") or []
                if cits:
                    cols = st.columns(min(len(cits), 4) + 1)
                    for i, c in enumerate(cits[:4]):
                        with cols[i]:
                            if st.button(f"[{c['marker']}] {c['filename']}", key=f"cit_{t['turn_no']}_{i}", type="tertiary",
                                         help=f"Open {c['filename']} §{c.get('section') or ''}"):
                                ss.ask_drawer = (c["chunk_id"], c["generation"], c.get("score"))
                                st.rerun()

        # Keep the newest turn in view: scroll the conversation box to the bottom whenever a turn is added
        # or the session changes (not when only the source drawer opens, so reading position is kept).
        seen = (ss.ask_session, len(turns))
        if ss.get("ask_seen") != seen:
            ss.ask_seen = seen
            with st.container(key="ask_scroll"):
                st.html(
                    f"<script>/* {seen[0]}:{seen[1]} */(function(){{let n=0;const go=()=>{{"
                    "const el=document.querySelector('.st-key-ask_conv');"
                    "if(el){el.scrollTop=el.scrollHeight;}if(++n<8)setTimeout(go,120);};go();})();</script>",
                    unsafe_allow_javascript=True,
                )

        # Filters (FR-K05)
        docs = safe_get("/documents", {"facets": {}}, limit=1) or {}
        fac = docs.get("facets", {})
        f1, f2, f3, f4, f5, f6 = st.columns([1.35, 1.25, 1.1, 0.42, 0.62, 1.5], vertical_alignment="center")
        with f1:
            ftype = st.selectbox("Document type", [None] + fac.get("type", []), format_func=lambda x: "Document type" if x is None else x, label_visibility="collapsed", key="ask_ftype")
        with f2:
            fprod = st.selectbox("Product", [None] + fac.get("product", []), format_func=lambda x: "Product" if x is None else x, label_visibility="collapsed", key="ask_fprod")
        with f3:
            fver = st.selectbox("Version", [None] + fac.get("version", []), format_func=lambda x: "Version" if x is None else x, label_visibility="collapsed", key="ask_fver")
        with f4:
            md('<div style="padding-top:.1rem">Top-k</div>')
        with f5:
            k = st.number_input("Top-k", min_value=1, max_value=20, value=5, step=1, label_visibility="collapsed", key="ask_k")
        with f6:
            chips = [f"{n} = {v}" for n, v in (("type", ftype), ("product", fprod), ("version", fver)) if v]
            if chips:
                md(" ".join(f'<span class="ip-chip">{esc(c)}</span>' for c in chips))

        with st.form("ask_form", clear_on_submit=True, border=True):
            q1, q2 = st.columns([8, 1], vertical_alignment="center")
            with q1:
                q = st.text_input("Question", placeholder="Ask about policies, metrics or products", label_visibility="collapsed", max_chars=2000)
            with q2:
                go = st.form_submit_button("Ask", type="primary", use_container_width=True)
        if go:
            if not q.strip():
                st.warning("Type a question first.")
            else:
                filters = {k2: v for k2, v in (("type", ftype), ("product", fprod), ("version", fver)) if v}
                _send(q.strip(), filters, int(k))
        if ss.get("ask_err"):
            show_error(ss.pop("ask_err"))

with side, st.container(key="ask_side"):
    if drawer_open:
        cid, gen, score = ss.ask_drawer
        ch = safe_get(f"/chunks/{cid}", None, generation=gen)
        t1, t2 = st.columns([6, 1], vertical_alignment="center")
        with t1:
            md(f'<div class="ip-title ip-mono" style="font-size:1.35rem">{esc(ch["filename"] if ch else cid)}</div>')
        with t2:
            if st.button("", icon=":material/close:", key="drawer_close", help="Close"):
                ss.ask_drawer = None
                st.rerun()
        if not ch:
            st.warning("This chunk is no longer in the active index generation.")
        else:
            meta = [("Section", ch.get("section") or "—"), ("Page", ch.get("page") or "—"), ("Type", ch["type"]), ("Version", ch["version"]),
                    ("Effective", ch.get("effective_date") or "—"), ("Score", f"{score:.2f}" if score is not None else "—")]
            md('<div class="ip-metarow">' + "".join(f'<div><div class="k">{k}</div><div class="v">{esc(str(v))}</div></div>' for k, v in meta) + "</div>")
            # highlight the cited quote(s) from the turn that opened the drawer
            text = esc(ch["text"])
            quotes = []
            for t in turns:
                for c in t.get("citations") or []:
                    if c["chunk_id"] == cid and c.get("quote"):
                        quotes.append(esc(c["quote"]))
            for qt in sorted(set(quotes), key=len, reverse=True):
                if qt in text:
                    text = text.replace(qt, f"<mark>{qt}</mark>", 1)
            md(f'<div class="ip-chunk">{text}</div>')
            md(f'<div class="ip-stats" style="margin-top:1rem">Chunk {esc(ch["chunk_id"])} · {fmt_int(ch["chars"])} chars · {ch.get("overlap", 150)} overlap</div>')
            st.divider()
            b1, b2, b3 = st.columns([1.2, 1.1, 1.2], vertical_alignment="center")
            with b1:
                if st.button("Previous chunk", disabled=not ch.get("prev_id"), use_container_width=True):
                    ss.ask_drawer = (ch["prev_id"], gen, None)
                    st.rerun()
            with b2:
                if st.button("Next chunk", disabled=not ch.get("next_id"), use_container_width=True):
                    ss.ask_drawer = (ch["next_id"], gen, None)
                    st.rerun()
            with b3:
                cite = f"{ch['filename']} §{ch.get('section') or ''}" + (f" p.{ch['page']}" if ch.get("page") else "") + f" (v{ch['version']}, {ch['chunk_id']})"
                with st.popover("Copy citation", use_container_width=True):
                    st.code(cite, language=None)
    else:
        md('<div class="ip-title" style="font-size:1.35rem">Sources:</div>')
        md('<hr style="margin:.4rem 0 .6rem 0; border-color: var(--ip-border)"/>')
        last_cits = []
        for t in reversed(turns):
            if t["role"] == "assistant":
                last_cits = t.get("citations") or []
                break
        if not last_cits:
            md('<div class="ip-sub">Sources for the latest answer appear here.</div>')
        for i, c in enumerate(last_cits):
            loc = (c.get("section") or "") + (f" · p.{c['page']}" if c.get("page") else "")
            md(f'<div class="ip-src"><div class="m">[{c["marker"]}]</div><div><div class="fn">{esc(c["filename"])}</div>'
               f'<div class="meta">{esc(loc)}</div><div style="display:flex;gap:1rem;align-items:center;margin-top:.25rem">'
               f'<span class="ip-chip">{esc(c["type"])}</span><span class="ip-mono">v{esc(c["version"])}</span>'
               f'<span class="ip-mono" style="margin-left:auto">{c.get("score") or 0:.2f}</span></div></div></div>')
            if st.button("Open source", key=f"src_open_{i}", type="tertiary"):
                ss.ask_drawer = (c["chunk_id"], c["generation"], c.get("score"))
                st.rerun()
