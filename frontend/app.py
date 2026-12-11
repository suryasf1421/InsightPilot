"""InsightPilot Streamlit entry point: `streamlit run app.py` (binds 127.0.0.1:8501 via .streamlit/config.toml)."""
from __future__ import annotations

import streamlit as st
import streamlit.components.v1 as components

from ui.components.shell import health_cached, sidebar
from ui.theme import apply_native_theme, css, load_dark

st.set_page_config(page_title="InsightPilot", page_icon=":material/flight:", layout="wide", initial_sidebar_state="expanded")

if "dark" not in st.session_state:
    st.session_state.dark = load_dark()
st.html(css())

P = "ui/pages/"
pages = {
    "ask": st.Page(P + "ask.py", title="Ask", icon=":material/chat_bubble:", url_path="ask", default=True),
    "kb": st.Page(P + "knowledge_base.py", title="Knowledge base", icon=":material/menu_book:", url_path="knowledge-base"),
    "new": st.Page(P + "new_analysis.py", title="New analysis", icon=":material/play_arrow:", url_path="new-analysis"),
    "runs": st.Page(P + "runs.py", title="Runs", icon=":material/stacks:", url_path="runs"),
    "approvals": st.Page(P + "approvals.py", title="Approvals", icon=":material/fact_check:", url_path="approvals"),
    "eval": st.Page(P + "evaluation.py", title="Evaluation", icon=":material/bar_chart:", url_path="evaluation"),
    "traces": st.Page(P + "traces.py", title="Traces", icon=":material/account_tree:", url_path="traces"),
    "system": st.Page(P + "system.py", title="System", icon=":material/settings:", url_path="system"),
    "run": st.Page(P + "run.py", title="Run", icon=":material/stacks:", url_path="run"),
    "review": st.Page(P + "review.py", title="Approve report", icon=":material/fact_check:", url_path="review"),
    "report": st.Page(P + "report.py", title="Report", icon=":material/description:", url_path="report"),
}
st.session_state["_pages"] = pages

nav = st.navigation(list(pages.values()), position="hidden")
want = "dark" if st.session_state.dark else "light"
if st._config.get_option("theme.base") != want or st.session_state.pop("_theme_reload", False):
    # The native theme is delivered when the browser session starts, so after changing it reload the page once.
    apply_native_theme(st.session_state.dark)
    components.html("<script>window.parent.location.reload()</script>", height=0)
    st.stop()
h = health_cached()
cur = next((k for k, v in pages.items() if v.url_path == nav.url_path), None)
sidebar(pages, (h or {}).get("pending_approvals", 0), cur)
nav.run()
