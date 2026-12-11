"""System configuration and health (FR-S01..S05, mock screen 12)."""
from __future__ import annotations

import streamlit as st

from ui.client import ApiErr, api
from ui.components.shell import esc, fmt_int, fmt_time, header, md, safe_get, show_error, topbar

topbar([("System", None)])
ss = st.session_state
cfg = safe_get("/config", {}) or {}
h = ss.get("sys_deep") or safe_get("/health", {}) or {}

header("System", "Configuration is read from environment variables. Restart the service to change it.")

STATE = {"ok": ("var(--ip-success)", "Connected"), "not_checked": ("var(--ip-grey)", "Not checked"), "unavailable": ("var(--ip-warning)", "Key missing"),
         "error": ("var(--ip-error)", "Error"), "degraded": ("var(--ip-warning)", "Degraded")}


def state(s: dict | None, override: str | None = None) -> str:
    st_ = (s or {}).get("status", "not_checked")
    c, t = STATE.get(st_, ("var(--ip-grey)", st_))
    t = override or t
    err = (s or {}).get("error")
    tail = f' <span class="ip-sub" style="font-size:.85rem">({esc(err)})</span>' if err else ""
    return f'<span class="ip-stat" style="color:{c};font-family:IBM Plex Sans"><span class="ip-dot" style="background:{c}"></span>{esc(t)}</span>{tail}'


def grid(left: list[tuple[str, str]], right: list[tuple[str, str]]) -> str:
    def col(rows):
        return "".join(f'<div class="ip-kv2"><div class="k">{esc(k)}</div><div class="v">{v}</div></div>' for k, v in rows)
    return f'<div class="ip-grid2"><div>{col(left)}</div><div class="r">{col(right)}</div></div>'


offline = cfg.get("offline")
with st.container(border=True, key="sys_llm"):
    c1, c2 = st.columns([4, 1], vertical_alignment="center")
    c1.markdown('<div class="ip-cardtitle">LLM backend</div>', unsafe_allow_html=True)
    with c2:
        if st.button("Check connection", icon=":material/power:", use_container_width=True):
            with st.spinner("Probing Gemini generation and embeddings…"):
                try:
                    ss.sys_deep = api().get("/health", deep="true")
                except ApiErr as e:
                    show_error(e)
            st.rerun()
    backend = "fake (OFFLINE / TEST)" if offline else "gemini"
    key = "Offline — no key used" if offline else (f'{"Set · ••••••••" if cfg.get("gemini_key") == "Set" else "Not set"}')
    md(grid([
        ("Active backend", f'{esc(backend)} &nbsp; {state(h.get("generation"))}'),
        ("Model", esc(h.get("model") or cfg.get("gemini_model", ""))),
        ("Embedding model", f'{esc(h.get("embedding_model") or cfg.get("embedding_model", ""))} · {cfg.get("embedding_dim", "")}d &nbsp; {state(h.get("embedding"))}'),
        ("API key", esc(key)),
        ("Last check", fmt_time(h.get("probe_checked_at"), True) if h.get("probe_checked_at") else "Not checked"),
    ], [
        ("Timeout", f'{cfg.get("gemini_timeout_seconds", "—")} s'),
        ("Max concurrent calls", str(cfg.get("gemini_max_concurrency", "—"))),
        ("Max output tokens", fmt_int(cfg.get("gemini_max_output_tokens"))),
        ("Temperature", str(cfg.get("gemini_temperature", "—"))),
        ("LangSmith", f'{esc(cfg.get("langsmith", "disabled"))} · {esc(cfg.get("langsmith_project", ""))}'),
    ]))
st.write("")
idx = h.get("index", {})
cal = cfg.get("calibration")
thr = f'{cfg.get("min_score", 0):.2f}' + (" (calibrated)" if cal else (" (offline calibration)" if offline else " (default)"))
with st.container(border=True, key="sys_kb"):
    md('<div class="ip-cardtitle">Knowledge base</div>')
    md(grid([
        ("Vector store", f'ChromaDB · {esc(cfg.get("chroma_dir", "state/chroma"))}'),
        ("Embedding fingerprint", esc(cfg.get("embedding_fingerprint", ""))),
        ("Documents", fmt_int(idx.get("documents"))),
        ("Index generation", str(idx.get("generation") or "—")),
    ], [
        ("Chunks", fmt_int(idx.get("chunks"))),
        ("Top-k", str(cfg.get("top_k", 5))),
        ("Abstention threshold", esc(thr)),
        ("Pending changes", fmt_int(idx.get("pending"))),
    ]))
st.write("")
with st.container(border=True, key="sys_agent"):
    md('<div class="ip-cardtitle">Agent limits and safety</div>')
    appr = cfg.get("approval_key") == "Set"
    ok = '<span class="ip-ico ok" style="margin-right:.45rem">✓</span>'
    bad = '<span class="ip-ico err" style="margin-right:.45rem">✕</span>'
    md(grid([
        ("Token budget", f'{fmt_int(cfg.get("token_budget"))} est.'),
        ("Max steps", str(cfg.get("max_steps"))),
        ("Max replans", str(cfg.get("max_replans"))),
        ("Max model calls", str(cfg.get("max_model_calls"))),
        ("Wall clock", f'{int(cfg.get("run_timeout_seconds", 600)) // 60} min'),
    ], [
        ("Dataset access", "🔒 Read-only"),
        ("SQL timeout", f'{cfg.get("sql_timeout_seconds")} s'),
        ("Approval key", f'{ok}Set · ••••••••' if appr else f'{bad}Not set — approvals are disabled'),
        ("API binding", esc(cfg.get("api_binding", ""))),
        ("Build", esc(cfg.get("build_hash", ""))),
    ]))
