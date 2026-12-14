"""Start an analysis run (FR-A01..A04, mock screen 4)."""
from __future__ import annotations

import streamlit as st

from ui.client import ApiErr, api, rid
from ui.components.shell import esc, header, md, safe_get, show_error, topbar

topbar([("Analysis", None), ("New analysis", None)])
ss = st.session_state
ss.setdefault("na_objective", "Which regions grew fastest last quarter and what drove it?")
# A widget's state can't be changed after the widget renders in the same run, so the upload handler stashes the
# newly added dataset ids here and they are ticked (and everything else unticked) before the checkboxes render.
if "_na_select_next" in ss:
    new_ids = set(ss.pop("_na_select_next"))
    for k in [k for k in ss.keys() if str(k).startswith("na_ds_")]:
        ss[k] = False
    for i in new_ids:
        ss[f"na_ds_{i}"] = True
EXAMPLES = ["Why did EMEA drop in Q2 2026?", "LATAM Q4 2025 net revenue in USD", "ANZ channel mix in 2026"]

header("New analysis", "The agent reads your data, never changes it, and asks before saving a report.")
cfg = safe_get("/config", {}) or {}
datasets = (safe_get("/datasets", {"items": []}, limit=100) or {}).get("items", [])
if datasets and not any(str(k).startswith("na_ds_") for k in ss.keys()):  # first visit: the bundled dataset is ticked
    first = next((d for d in datasets if d["kind"] == "bundled"), datasets[0])
    ss[f"na_ds_{first['dataset_id']}"] = True

_, mid, _ = st.columns([0.6, 4, 0.6])
with mid:
    with st.container(border=True, key="na_card"):
        md('<div class="ip-cardtitle" style="font-size:1.2rem">Objective</div>')
        st.text_area("Objective", key="na_objective", height=110, max_chars=2000, label_visibility="collapsed")
        ex = st.columns([1.15, 1.3, 1.05, 0.6])
        for i, e in enumerate(EXAMPLES):
            with ex[i]:
                st.button(e, key=f"na_ex_{i}", type="tertiary", on_click=ss.__setitem__, args=("na_objective", e))
        md('<hr class="ip-hr2"/>')
        md('<div class="ip-cardtitle" style="font-size:1.2rem">Datasets</div>')
        d1, d2 = st.columns(2)
        with d1:
            if datasets:
                st.caption("Tick one or more. Several ticked files are analysed together, so the agent can join them.")
                box = st.container(key="na_ds", height=360 if len(datasets) > 4 else "content", border=len(datasets) > 4)
                with box:
                    for d in datasets:
                        n = len(d.get("tables") or d.get("row_counts") or {})
                        st.checkbox(f"{d['display_name']} · {n} table{'s' if n != 1 else ''}", key=f"na_ds_{d['dataset_id']}")
                        if d.get("description"):
                            md(f'<div class="ip-sub" style="font-size:.85rem;margin:-.5rem 0 .5rem 1.9rem">{esc(d["description"])}</div>')
            else:
                st.warning("No dataset is registered. Run the seed script first.")
            selected = [d for d in datasets if ss.get(f"na_ds_{d['dataset_id']}")]
            n_tables = sum(len(d.get("tables") or d.get("row_counts") or {}) for d in selected)
            md(f'<div class="ip-sub" style="font-size:.95rem">🔒 Opened read-only · {len(selected)} selected, {n_tables} tables</div>')
        with d2:
            with st.popover("Upload data", icon=":material/upload:", use_container_width=True):
                up = st.file_uploader("CSV / Excel files or a SQLite database", type=["csv", "xlsx", "db", "sqlite"], accept_multiple_files=True,
                                      key="na_upload")
                st.caption("CSV (UTF-8) or Excel .xlsx with a header row, up to 50 MB combined and 500,000 rows per file or sheet. Each file "
                           "becomes its own dataset named after the file (each Excel sheet is a table), with a local schema summary. "
                           "In live mode, analysis can send the schema and query results to Gemini.")
                if up and st.button("Validate and add", type="primary"):
                    try:
                        added = api().upload("/datasets", [(f.name, f.getvalue()) for f in up])["items"]
                        ss["_na_select_next"] = [d["dataset_id"] for d in added]
                        st.success("Added " + ", ".join(d["display_name"] for d in added))
                        st.rerun()
                    except ApiErr as e:
                        show_error(e)
        md('<hr class="ip-hr2"/>')
        md('<div class="ip-cardtitle" style="font-size:1.2rem">Limits</div>')
        l1, l2, l3, l4, l5 = st.columns([0.9, 1.2, 0.5, 0.9, 1.2], vertical_alignment="center")
        l1.markdown("Token budget")
        budget = l2.number_input("Token budget", 1000, 60000, int(cfg.get("token_budget", 60000)), step=1000, label_visibility="collapsed")
        l3.markdown("est.")
        l4.markdown("Max steps")
        steps = l5.number_input("Max steps", 1, 15, int(cfg.get("max_steps", 15)), step=1, label_visibility="collapsed")
        md('<div class="ip-sub" style="font-size:.95rem">The run summarises and stops at 85% of the budget.</div>')
        md('<hr class="ip-hr2"/>')
        a1, a2 = st.columns([1, 4], vertical_alignment="center")
        a1.markdown("**Approval**")
        a2.markdown("🛡️ You will review the report before anything is saved.")
        md('<hr class="ip-hr2"/>')
        _, c1, c2 = st.columns([4, 0.8, 1.3], vertical_alignment="center")
        with c1:
            if st.button("Cancel", type="tertiary", use_container_width=True):
                st.switch_page(ss["_pages"]["runs"])
        with c2:
            start = st.button("Start analysis", type="primary", use_container_width=True, disabled=not selected)
        if start:
            obj = (ss.na_objective or "").strip()
            if not obj:
                st.warning("Describe what you want to analyse.")
            else:
                try:
                    payload = {"objective": obj, "dataset_ids": [d["dataset_id"] for d in selected],
                               "token_budget": int(budget), "max_steps": int(steps)}
                    if ss.get("_run_payload") != payload:
                        ss["_run_payload"], ss["_run_request"] = payload, rid()
                    r = api().post("/run", payload, request_id=ss["_run_request"])
                except ApiErr as e:
                    if e.code == "RUN_BUSY":
                        st.warning(f"Another run is in progress. {esc(e.message)}")
                    else:
                        show_error(e)
                else:
                    ss.pop("_run_payload", None)
                    ss.pop("_run_request", None)
                    st.query_params.clear()
                    st.switch_page(ss["_pages"]["run"], query_params={"run": r["run_id"]})
