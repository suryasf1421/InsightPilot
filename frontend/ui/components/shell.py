"""App shell: sidebar navigation, top bar, banners and small render helpers shared by every page."""
from __future__ import annotations

import html
import json
from datetime import datetime, timezone

import streamlit as st

from ui.client import ApiErr, api
from ui.theme import apply_native_theme, save_dark

esc = html.escape

STATUS_BADGE = {
    "Running": ("running", "●"), "Awaiting approval": ("warning", "⚑"), "Completed": ("success", "✓"),
    "Stopped": ("grey", "■"), "Failed": ("error", "✕"), "Rejected": ("error", "✕"), "Write failed": ("error", "!"),
    "Partial": ("warning", "◐"), "Queued": ("grey", "○"),
}
DOT = {"running": "var(--ip-running)", "warning": "var(--ip-warning)", "success": "var(--ip-success)", "grey": "var(--ip-grey)", "error": "var(--ip-error)"}
DOC_STATUS = {"Indexed": "success", "Updated": "running", "Added": "running", "Pending": "warning", "Removed": "grey", "Error": "error"}


# ---------- formatting ----------
def fmt_int(v) -> str:
    try:
        return f"{int(v):,}"
    except (TypeError, ValueError):
        return "—"


def fmt_time(ts: str | None, with_date: bool = False) -> str:
    """UTC ISO timestamp -> operator local time (the API returns UTC)."""
    if not ts:
        return "—"
    try:
        d = datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone()
    except ValueError:
        return ts
    return d.strftime("%Y-%m-%d %H:%M" if with_date else "%H:%M")


def fmt_clock(ms: int | float | None) -> str:
    s = int((ms or 0) / 1000)
    return f"{s // 60}:{s % 60:02d}"


def fmt_bytes(n: int | None) -> str:
    if n is None:
        return "—"
    return f"{n / 1024:.1f} KB" if n >= 1024 else f"{n} B"


def badge(status: str | None, text: str | None = None) -> str:
    kind, ic = STATUS_BADGE.get(status or "", ("grey", "●"))
    return f'<span class="ip-badge ip-b-{kind}"><span>{ic}</span>{esc(text or status or "—")}</span>'


def dot_status(status: str, kind: str | None = None) -> str:
    kind = kind or STATUS_BADGE.get(status, ("grey", ""))[0]
    color = DOT.get(kind, "var(--ip-grey)")
    return f'<span class="ip-stat" style="color:{color}"><span class="ip-dot" style="background:{color}"></span>{esc(status)}</span>'


def md(htm: str) -> None:
    st.markdown(htm, unsafe_allow_html=True)


def page_link(page: str, label: str, **params) -> str:
    q = "&".join(f"{k}={esc(str(v))}" for k, v in params.items())
    return f'<a href="./{page}{"?" + q if q else ""}" target="_self" class="ip-link">{esc(label)}</a>'


# ---------- data ----------
def safe_get(path: str, default=None, **params):
    try:
        return api().get(path, **params)
    except ApiErr:
        return default


@st.cache_data(ttl=3, show_spinner=False)
def health_cached() -> dict | None:
    try:
        return api().get("/health")
    except ApiErr:
        return None


@st.cache_data(ttl=30, show_spinner=False)
def config_cached() -> dict | None:
    try:
        return api().get("/config")
    except ApiErr:
        return None


def provider_label(h: dict | None) -> str:
    if not h:
        return "API unavailable"
    if h.get("offline"):
        return "Offline demo"
    return f"Gemini {h.get('model', '')}".strip()


# ---------- shell ----------
PARENT = {"run": "runs", "report": "runs", "review": "approvals"}


def sidebar(pages: dict, pending: int, current: str | None = None) -> None:
    current = PARENT.get(current, current)
    with st.sidebar:
        md('<div class="ip-brand">InsightPilot</div>')
        groups = [("KNOWLEDGE", ["ask", "kb"]), ("ANALYSIS", ["new", "runs", "approvals"]), ("QUALITY", ["eval", "traces"]), ("SYSTEM", ["system"])]
        for head, keys in groups:
            md(f'<div class="ip-navhead">{head}</div>')
            for k in keys:
                p = pages[k]
                if k == current:
                    st.html(f"<style>.st-key-nav_{k} a p, .st-key-nav_{k} a [data-testid=stIconMaterial] {{color: var(--ip-teal) !important; font-weight: 600;}}"
                            f".st-key-nav_{k} {{ position: relative; }} .st-key-nav_{k}::before {{ content:''; position:absolute; left:-1.05rem; top:.1rem; bottom:.1rem; width:4px; background: var(--ip-teal); border-radius: 0 3px 3px 0; }}</style>")
                box = st.container(key=f"nav_{k}")
                if k == "approvals" and pending:
                    c1, c2 = box.columns([5, 1], vertical_alignment="center")
                    with c1:
                        st.page_link(p, label=p.title, icon=p.icon)
                    with c2:
                        md(f'<span class="ip-count">{pending}</span>')
                else:
                    box.page_link(p, label=p.title, icon=p.icon)


def toggle_theme() -> None:
    st.session_state.dark = not st.session_state.get("dark", False)
    save_dark(st.session_state.dark)
    apply_native_theme(st.session_state.dark)
    st.session_state._theme_reload = True


def topbar(crumbs: list[tuple[str, str | None]]) -> None:
    """Breadcrumb + provider status + theme toggle (FR-UI-01)."""
    h = health_cached()
    parts = []
    for label, link in crumbs:
        parts.append(f'<a href="./{link}" target="_self" class="ip-crumblink">{esc(label)}</a>' if link else f"<span>{esc(label)}</span>")
    c1, c2, c3 = st.columns([6, 3.2, 0.42], vertical_alignment="center")
    with c1:
        md('<div class="ip-topbar"><div class="ip-crumb">' + '<span class="sep">/</span>'.join(parts) + "</div></div>")
    with c2:
        _status_live()
    with c3:
        dark = st.session_state.get("dark", False)
        st.button("", icon=":material/light_mode:" if dark else ":material/dark_mode:", key="theme_toggle", on_click=toggle_theme,
                  help="Switch to light mode" if dark else "Switch to dark mode")
    md('<hr class="ip-hr"/>')
    if h is None:
        api_down()
    elif h.get("offline"):
        md('<div class="ip-banner offline"><b>OFFLINE / TEST mode.</b> A scripted fake model and hash embeddings are active. '
           'Results show that the pipeline works; they are not live quality evidence. Set <code>GEMINI_API_KEY</code> and '
           '<code>APP_ENV=local</code> with <code>LLM_BACKEND=gemini</code> in <code>.env</code> for live Gemini.</div>')


@st.fragment(run_every=5)
def _status_live() -> None:
    """Re-polls the health endpoint on its own, so the docs-indexed count updates without a page interaction."""
    _status(health_cached())


def _status(h: dict | None) -> None:
    if not h:
        md('<div class="ip-status"><span class="ip-dot" style="background:var(--ip-error)"></span>API unavailable</div>')
        return
    idx = h.get("index", {})
    ok = h.get("key") in ("set", "offline") and h.get("generation", {}).get("status") != "error"
    color = "var(--ip-success)" if ok else ("var(--ip-warning)" if h.get("key") == "missing" else "var(--ip-error)")
    label = provider_label(h) if h.get("offline") else "Gemini"
    extra = " · key missing" if h.get("key") == "missing" else ""
    md(f'<div class="ip-status"><span class="ip-dot" style="background:{color}"></span>{esc(label)} · {fmt_int(idx.get("documents", 0))} docs indexed{extra}</div>')


def api_down() -> None:
    md('<div class="ip-banner error"><b>The InsightPilot API is not reachable</b> at <code>http://127.0.0.1:8000</code>. '
       'Start it in PowerShell from the project folder, then press Retry:<br/>'
       '<code>.\\.venv\\Scripts\\python.exe -m uvicorn insightpilot.api.main:app --host 127.0.0.1 --port 8000</code><br/>'
       'or run <code>.\\scripts\\start.ps1</code> to start both services.</div>')
    if st.button("Retry", key="api_retry"):
        health_cached.clear()
        st.rerun()
    st.stop()


def header(title: str, sub: str | None = None, title_html: str | None = None) -> None:
    md(f'<div class="ip-title">{title_html or esc(title)}</div>')
    if sub:
        md(f'<div class="ip-sub">{sub}</div>')


def show_error(e: ApiErr) -> None:
    hint = " You can retry." if e.retryable else ""
    st.error(f"{e.message} ({e.code}).{hint}")


def kv_rows(rows: list[tuple[str, str]]) -> str:
    return "".join(f'<div class="ip-kv"><div class="k">{esc(k)}</div><div class="v">{v}</div></div>' for k, v in rows)


def card_title(t: str, right: str = "") -> None:
    md(f'<div class="ip-cardtitle">{esc(t)}{right}</div>')


@st.dialog("Source", width="large")
def chunk_dialog(chunk_id: str, generation: int) -> None:
    """Citation viewer used from the report page (same content as the Ask drawer)."""
    ch = safe_get(f"/chunks/{chunk_id}", None, generation=generation)
    if not ch:
        st.warning("This chunk is not available in that index generation.")
        return
    md(f'<div class="ip-title ip-mono" style="font-size:1.2rem">{esc(ch["filename"])}</div>')
    meta = [("Section", ch.get("section") or "—"), ("Page", ch.get("page") or "—"), ("Type", ch["type"]), ("Version", ch["version"]),
            ("Effective", ch.get("effective_date") or "—")]
    md('<div class="ip-metarow">' + "".join(f'<div><div class="k">{k}</div><div class="v">{esc(str(v))}</div></div>' for k, v in meta) + "</div>")
    md(f'<div class="ip-chunk">{esc(ch["text"])}</div>')
    md(f'<div class="ip-stats" style="margin-top:.8rem">Chunk {esc(ch["chunk_id"])} · {fmt_int(ch["chars"])} chars · {ch.get("overlap", 150)} overlap · generation {generation}</div>')


def json_pretty(o) -> str:
    return json.dumps(o, indent=2, ensure_ascii=False, default=str)


def now_utc() -> datetime:
    return datetime.now(timezone.utc)
