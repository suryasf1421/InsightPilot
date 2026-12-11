"""Knowledge base management (FR-K13..K20, mock screen 3)."""
from __future__ import annotations

import time

import streamlit as st

from ui.client import ApiErr, api
from ui.components.shell import DOC_STATUS, dot_status, esc, fmt_int, fmt_time, header, health_cached, md, safe_get, show_error, topbar

topbar([("Knowledge", None), ("Knowledge base", None)])
ss = st.session_state
ss.setdefault("kb_page", 0)
ss.setdefault("kb_job", None)
PAGE = 8


def _upload(files) -> None:
    if not files:
        return
    payload = [(f.name, f.getvalue()) for f in files]
    try:
        res = api().upload("/documents", payload)
    except ApiErr as e:
        show_error(e)
        return
    bad = [r for r in res.get("items", []) if r.get("error")]
    st.toast(f"Accepted {res.get('accepted', 0)} of {len(payload)} file(s). Press Re-index changes to index them.")
    for r in bad:
        st.warning(f"{r['filename']}: {r['error']}")
    st.cache_data.clear()


def _reindex(mode: str) -> None:
    try:
        job = api().post("/reindex", {"mode": mode, "confirm_full": mode == "full"})
        ss.kb_job = job["job_id"]
    except ApiErr as e:
        ss.kb_err = e


@st.dialog("Full rebuild")
def confirm_full() -> None:
    st.write("Rebuild every chunk and embedding into a new index generation. The current generation keeps serving until the new one is complete.")
    c1, c2 = st.columns(2)
    if c1.button("Cancel", use_container_width=True):
        st.rerun()
    if c2.button("Rebuild", type="primary", use_container_width=True):
        _reindex("full")
        st.rerun()


# filters first so totals reflect them
docs_all = safe_get("/documents", {}, limit=1) or {}
fac = docs_all.get("facets", {})
emb = docs_all.get("embedding", {})

h1, h2 = st.columns([1.55, 1.45], vertical_alignment="top")
with h1:
    header("Knowledge base", f'{fmt_int(docs_all.get("total", 0))} documents · {fmt_int(docs_all.get("active_chunks", 0))} chunks · '
                             f'embedding model {esc(emb.get("model", "—"))}')
with h2:
    b1, b2, b3 = st.columns([1.1, 1, 1.25])
    with b1:
        with st.popover("Add files", icon=":material/upload:", use_container_width=True, type="primary"):
            pdfs = st.file_uploader("Upload PDF(s)", type=["pdf"], accept_multiple_files=True, key="kb_up_pdf")
            if pdfs and st.button("Register PDFs", key="kb_reg_pdf"):
                _upload(pdfs)
            files = st.file_uploader("Upload files…", type=["pdf", "md", "markdown", "html", "htm", "txt"], accept_multiple_files=True, key="kb_up_any")
            if files and st.button("Register files", key="kb_reg_any"):
                _upload(files)
            folder = st.file_uploader("Add from folder…", accept_multiple_files="directory", type=["pdf", "md", "markdown", "html", "htm", "txt"], key="kb_up_dir")
            if folder and st.button("Register folder", key="kb_reg_dir"):
                _upload(folder)
            st.caption("PDF, Markdown, HTML or TXT · up to 20 MB per file · 100 files per upload.")
    with b2:
        if st.button("Full rebuild", use_container_width=True, disabled=bool(docs_all.get("job_running"))):
            confirm_full()
    with b3:
        st.button("Re-index changes", type="primary", use_container_width=True, on_click=_reindex, args=("incremental",),
                  disabled=bool(docs_all.get("job_running")))
if ss.get("kb_err"):
    show_error(ss.pop("kb_err"))


@st.fragment(run_every=1.5)
def job_status() -> None:
    jid = ss.kb_job
    if jid:
        j = safe_get(f"/jobs/{jid}")
        if j and j["status"] in ("queued", "running"):
            p = j.get("progress") or {}
            done, total = p.get("done", 0), p.get("total", 0) or 1
            md(f'<div class="ip-card" style="padding:.7rem 1rem"><span class="ip-dot" style="background:var(--ip-running)"></span>'
               f'Re-indexing ({esc(j.get("kind") or "")}) · {esc(p.get("stage", "embedding"))} · {done}/{total}</div>')
            st.progress(min(1.0, done / total))
            return
        if j and j["status"] == "failed":
            st.error(f"Re-index failed: {j.get('error')}. The previous index generation is still active.")
        ss.kb_job = None
        health_cached.clear()  # top-bar "docs indexed" count must reflect the new generation immediately
        st.rerun(scope="app")
    last = (safe_get("/documents", {}, limit=1) or {}).get("last_reindex")
    if last:
        c = last.get("counts", last)
        color = "var(--ip-success)" if not last.get("error_count") else "var(--ip-warning)"
        md(f'<div class="ip-card" style="padding:.75rem 1rem"><span class="ip-dot" style="background:{color}"></span>'
           f'Last re-index {fmt_time(last.get("at") or last.get("ended_at"))} · {c.get("added", 0)} added · {c.get("updated", 0)} updated · '
           f'{c.get("removed", 0)} removed · {c.get("unchanged", 0)} unchanged</div>')
    else:
        md('<div class="ip-card" style="padding:.75rem 1rem"><span class="ip-dot" style="background:var(--ip-grey)"></span>Not indexed yet. Press Re-index changes.</div>')


job_status()
st.write("")

f0, f1, f2, f3, f4 = st.columns([2.3, 1, 1, 1, 1])
with f0:
    fname = st.text_input("Filter by file name", placeholder="Filter by file name", label_visibility="collapsed", icon=":material/search:", key="kb_fname")
opt = lambda name, key: st.selectbox(name, [None] + fac.get(key, []), format_func=lambda x: name if x is None else x, label_visibility="collapsed", key=f"kb_f_{key}")  # noqa: E731
with f1:
    ftype = opt("Type", "type")
with f2:
    fformat = opt("Format", "format")
with f3:
    fprod = opt("Product", "product")
with f4:
    fver = opt("Version", "version")

flt = (fname, ftype, fformat, fprod, fver)
if ss.get("kb_flt") != flt:
    ss.kb_flt, ss.kb_page = flt, 0
res = safe_get("/documents", {"items": [], "total": 0}, filename=fname or None, type=ftype, format=fformat, product=fprod, version=fver,
               offset=ss.kb_page * PAGE, limit=PAGE) or {"items": [], "total": 0}
items, total = res.get("items", []), res.get("total", 0)

rows = []
for d in items:
    removed = d["display_status"] == "Removed"
    fn = f'<span class="ip-mono{" ip-strike" if removed else ""}">{esc(d["filename"])}</span>'
    rows.append(f'<tr><td>{fn}</td><td>{esc(d["type"])}</td><td>{esc(d["format"])}</td><td>{esc(d["product"])}</td>'
                f'<td class="ip-mono">{esc(d["version"])}</td><td class="num ip-mono">{"—" if removed else d.get("chunk_count") or 0}</td>'
                f'<td class="num ip-mono">{"—" if removed else fmt_time(d.get("indexed_at"))}</td>'
                f'<td>{dot_status(d["display_status"], DOC_STATUS.get(d["display_status"], "grey"))}</td></tr>')
md('<div class="ip-tablewrap"><table class="ip-table"><thead><tr><th>File</th><th>Type</th><th>Format</th><th>Product</th><th>Version</th>'
   '<th class="num">Chunks</th><th class="num">Indexed</th><th>Status</th></tr></thead><tbody>' + "".join(rows) +
   ('' if rows else '<tr><td colspan="8">No documents match these filters.</td></tr>') + "</tbody></table></div>")

p1, _, p2, p3 = st.columns([3, 3, 0.8, 0.7], vertical_alignment="center")
with p1:
    md(f'<div class="ip-sub" style="margin:0">Showing {len(items)} of {total}</div>')
with p2:
    if st.button("Previous", disabled=ss.kb_page == 0, use_container_width=True):
        ss.kb_page -= 1
        st.rerun()
with p3:
    if st.button("Next", disabled=(ss.kb_page + 1) * PAGE >= total, use_container_width=True):
        ss.kb_page += 1
        st.rerun()

# Metadata edit / removal (FR-K16, FR-K17)
with st.expander("Edit metadata or remove a document"):
    choices = [d for d in items if d["display_status"] != "Removed"]
    if not choices:
        st.caption("No editable documents on this page.")
    else:
        pick = st.selectbox("Document", choices, format_func=lambda d: d["filename"], key="kb_edit_pick")
        with st.form("kb_edit"):
            c1, c2 = st.columns(2)
            title = c1.text_input("Title", pick["title"])
            dtype = c2.text_input("Type", pick["type"])
            prod = c1.text_input("Product", pick["product"])
            ver = c2.text_input("Version", pick["version"])
            eff = c1.text_input("Effective date (YYYY-MM-DD)", pick.get("effective_date") or "")
            if st.form_submit_button("Save metadata", type="primary"):
                body = {k: v for k, v in (("title", title), ("type", dtype), ("product", prod), ("version", ver), ("effective_date", eff)) if v and v != pick.get(k)}
                if body:
                    try:
                        api().patch(f"/documents/{pick['doc_id']}", body)
                        st.success("Saved. Metadata changes are applied on the next re-index.")
                        time.sleep(0.4)
                        st.rerun()
                    except ApiErr as e:
                        show_error(e)
        if st.button(f"Remove {pick['filename']}", key="kb_remove"):
            try:
                api().delete(f"/documents/{pick['doc_id']}")
                st.success("Marked for removal. Its chunks leave the index on the next re-index.")
                st.rerun()
            except ApiErr as e:
                show_error(e)
