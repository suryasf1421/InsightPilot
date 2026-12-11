"""Design tokens (SRS §10.1) and scoped CSS for light/dark themes."""
from __future__ import annotations

import json
from pathlib import Path

import streamlit as st

PREFS = Path(__file__).resolve().parents[1] / ".ui_prefs.json"

LIGHT = {"bg": "#FAFAF8", "panel": "#FFFFFF", "text": "#171717", "muted": "#525252", "border": "#E0E2E0", "teal": "#087D76",
         "teal_bg": "#E6F3F1", "success": "#137D39", "success_bg": "#E7F4EC", "warning": "#A65C08", "warning_bg": "#FBF0DF",
         "error": "#B3262A", "error_bg": "#FBE9E9", "running": "#2458C6", "running_bg": "#E8EEFB", "subtle": "#F1F2F0",
         "code_bg": "#F4F5F3", "kw": "#1F3FBF", "str": "#A31515", "on_teal": "#FFFFFF", "grey": "#8A8F8C"}
DARK = {"bg": "#111412", "panel": "#181D1B", "text": "#F1F4F2", "muted": "#B9C1BD", "border": "#343C38", "teal": "#3DCDC0",
        "teal_bg": "#173532", "success": "#5BD08A", "success_bg": "#16301F", "warning": "#F0B25A", "warning_bg": "#3A2A12",
        "error": "#F28B8E", "error_bg": "#3A1B1C", "running": "#8FB0FF", "running_bg": "#1B2742", "subtle": "#1F2523",
        "code_bg": "#0E1210", "kw": "#7FB4FF", "str": "#F0A27A", "on_teal": "#06201D", "grey": "#8C9590"}


def load_dark() -> bool:
    try:
        return bool(json.loads(PREFS.read_text(encoding="utf-8")).get("dark"))
    except (OSError, ValueError):
        return False


def save_dark(dark: bool) -> None:
    try:
        PREFS.write_text(json.dumps({"dark": dark}), encoding="utf-8")
    except OSError:
        pass


def palette() -> dict:
    return DARK if st.session_state.get("dark") else LIGHT


def apply_native_theme(dark: bool) -> None:
    p = DARK if dark else LIGHT
    opts = {"theme.base": "dark" if dark else "light", "theme.primaryColor": p["teal"], "theme.backgroundColor": p["bg"],
            "theme.secondaryBackgroundColor": p["subtle"], "theme.textColor": p["text"], "theme.borderColor": p["border"],
            "theme.sidebar.backgroundColor": p["panel"], "theme.sidebar.secondaryBackgroundColor": p["subtle"]}
    for k, v in opts.items():
        try:
            st._config.set_option(k, v)  # local single-operator app: theme preference is process-wide by design
        except Exception:  # noqa: BLE001
            pass


def css() -> str:
    p = palette()
    return f"""
<style>
:root {{ --ip-bg:{p['bg']}; --ip-panel:{p['panel']}; --ip-text:{p['text']}; --ip-muted:{p['muted']}; --ip-border:{p['border']};
  --ip-teal:{p['teal']}; --ip-teal-bg:{p['teal_bg']}; --ip-success:{p['success']}; --ip-success-bg:{p['success_bg']};
  --ip-warning:{p['warning']}; --ip-warning-bg:{p['warning_bg']}; --ip-error:{p['error']}; --ip-error-bg:{p['error_bg']};
  --ip-running:{p['running']}; --ip-running-bg:{p['running_bg']}; --ip-subtle:{p['subtle']}; --ip-code:{p['code_bg']}; --ip-grey:{p['grey']}; }}
html, body, [class*="css"] {{ font-family: 'IBM Plex Sans', system-ui, sans-serif; }}
.stApp {{ background: var(--ip-bg); }}
header[data-testid="stHeader"] {{ background: transparent; height: 0; }}
[data-testid="stToolbar"] {{ display: none; }}
.block-container {{ padding-top: 0.6rem !important; padding-left: 1.75rem !important; padding-right: 1.75rem !important; max-width: 100% !important; }}
section[data-testid="stSidebar"] {{ border-right: 1px solid var(--ip-border); min-width: 256px !important; max-width: 256px !important; }}
section[data-testid="stSidebar"] .block-container, section[data-testid="stSidebarContent"] {{ padding-top: 0 !important; }}
[data-testid="stSidebarHeader"] {{ height: 0.5rem; padding: 0; }}
.ip-brand {{ font-weight: 700; font-size: 1.35rem; padding: 0.55rem 0 0.9rem 0; border-bottom: 1px solid var(--ip-border); margin: 0 -1rem 0.6rem -1rem; padding-left: 1.4rem; color: var(--ip-text); }}
.ip-navhead {{ font-size: 0.78rem; font-weight: 600; letter-spacing: .06em; color: var(--ip-muted); margin: 0.9rem 0 0.15rem 0.2rem; }}
[data-testid="stSidebar"] a[data-testid="stPageLink-NavLink"] {{ border-radius: 6px; padding: 0.3rem 0.5rem; }}
.ip-count {{ display:inline-block; min-width: 1.5rem; text-align:center; border-radius: 999px; background: var(--ip-subtle); color: var(--ip-text);
  font-size: .8rem; padding: .05rem .45rem; margin-top: .45rem; border: 1px solid var(--ip-border); }}
.ip-topbar {{ display:flex; align-items:center; justify-content:space-between; min-height: 44px; }}
.ip-crumb {{ font-size: 1.05rem; color: var(--ip-text); }} .ip-crumb .sep {{ color: var(--ip-muted); margin: 0 .5rem; }}
.ip-status {{ font-size: .98rem; color: var(--ip-text); text-align: right; padding-top: .55rem; white-space: nowrap; }}
.ip-dot {{ display:inline-block; width:.62rem; height:.62rem; border-radius:50%; margin-right:.45rem; vertical-align: middle; }}
.ip-hr {{ border:0; border-top:1px solid var(--ip-border); margin: -.35rem -1.75rem .7rem -1.75rem; }}
h1.ip-title, .ip-title {{ font-size: 1.85rem; font-weight: 600; margin: .1rem 0 .1rem 0; color: var(--ip-text); line-height:1.25; }}
.ip-sub {{ color: var(--ip-muted); font-size: 1.02rem; margin-bottom: .6rem; }}
.ip-mono, code, pre {{ font-family: 'IBM Plex Mono', ui-monospace, monospace !important; }}
.ip-badge {{ display:inline-flex; align-items:center; gap:.35rem; border-radius:6px; padding:.12rem .55rem; font-size:.9rem; font-weight:500; border:1px solid transparent; white-space: nowrap; }}
.ip-b-running {{ background: var(--ip-running-bg); color: var(--ip-running); }}
.ip-b-success {{ background: var(--ip-success-bg); color: var(--ip-success); }}
.ip-b-warning {{ background: var(--ip-warning-bg); color: var(--ip-warning); }}
.ip-b-error {{ background: var(--ip-error-bg); color: var(--ip-error); }}
.ip-b-grey {{ background: var(--ip-subtle); color: var(--ip-muted); }}
.ip-b-teal {{ background: var(--ip-teal-bg); color: var(--ip-teal); }}
.ip-stat {{ display:inline-flex; align-items:center; gap:.4rem; white-space:nowrap; }}
.ip-chip {{ display:inline-block; background: var(--ip-subtle); border:1px solid var(--ip-border); border-radius:5px; padding:.05rem .45rem; font-family:'IBM Plex Mono',monospace; font-size:.82rem; color: var(--ip-muted); }}
.ip-card {{ background: var(--ip-panel); border:1px solid var(--ip-border); border-radius:8px; padding: 1rem 1.1rem; }}
.ip-cardtitle {{ font-size:1.3rem; font-weight:600; margin-bottom:.4rem; }}
.ip-table {{ width:100%; border-collapse: collapse; font-size: .97rem; background: var(--ip-panel); }}
.ip-table th {{ text-align:left; font-weight:600; padding:.55rem .7rem; border-bottom:1px solid var(--ip-border); background: var(--ip-subtle); }}
.ip-table td {{ padding:.5rem .7rem; border-bottom:1px solid var(--ip-border); vertical-align: top; }}
.ip-table td.num, .ip-table th.num {{ text-align:right; font-variant-numeric: tabular-nums; }}
.ip-tablewrap {{ border:1px solid var(--ip-border); border-radius:8px; overflow:hidden; }}
.ip-meter {{ height: 10px; background: var(--ip-subtle); border-radius: 6px; position: relative; overflow: visible; margin-top: .45rem; }}
.ip-meter > .fill {{ height: 100%; background: var(--ip-teal); border-radius: 6px; }}
.ip-meter > .mark {{ position:absolute; top:-6px; width:2px; height:22px; background: var(--ip-text); }}
.ip-meterlabel {{ font-size:1.02rem; }} .ip-meterlabel b {{ font-weight:600; margin-right:.6rem; }}
.ip-marktext {{ font-family:'IBM Plex Mono',monospace; font-size:.8rem; color: var(--ip-muted); position: relative; }}
.ip-scratch {{ background: var(--ip-subtle); border-radius:6px; padding:.5rem .7rem; font-family:'IBM Plex Mono',monospace; font-size:.86rem; margin-bottom:.5rem; color: var(--ip-text); }}
.ip-callout {{ border-radius:6px; padding:.65rem .8rem; margin-bottom:.5rem; display:flex; gap:.6rem; align-items:flex-start; }}
.ip-callout.warn {{ background: var(--ip-warning-bg); color: var(--ip-text); }} .ip-callout.warn .ic {{ color: var(--ip-warning); }}
.ip-callout.info {{ border:1px solid var(--ip-border); background: var(--ip-panel); }}
.ip-callout.err {{ background: var(--ip-error-bg); }}
.ip-step {{ display:grid; grid-template-columns: 1.7rem 11.8rem 8.6rem 1fr 4.4rem; align-items:center; gap:.5rem; padding:.55rem 0; border-bottom:1px solid var(--ip-border); }}
.ip-step .tool {{ font-family:'IBM Plex Mono',monospace; font-size:.86rem; color: var(--ip-muted); border-left:1px solid var(--ip-border); padding-left:.6rem; }}
.ip-step .name {{ font-family:'IBM Plex Mono',monospace; font-weight:600; }}
.ip-step .sum {{ border-left:1px solid var(--ip-border); padding-left:.6rem; }}
.ip-step .dur {{ font-family:'IBM Plex Mono',monospace; text-align:right; font-size:.88rem; white-space:nowrap; }}
.ip-ico {{ width:1.35rem; height:1.35rem; border-radius:50%; display:inline-flex; align-items:center; justify-content:center; color:#fff; font-size:.8rem; font-weight:700; }}
.ip-ico.ok {{ background: var(--ip-success); }} .ip-ico.err {{ background: var(--ip-error); }} .ip-ico.fix {{ background: transparent; color: var(--ip-warning); border:2px solid var(--ip-warning); }}
.ip-ico.run {{ background: transparent; border:2px dotted var(--ip-running); }} .ip-ico.warn {{ background: var(--ip-warning); }}
.ip-turnhead {{ color: var(--ip-muted); font-size:.98rem; margin-top:.9rem; }} .ip-turnhead b {{ color: var(--ip-text); font-weight:600; }}
.ip-turn {{ font-size:1.06rem; margin:.15rem 0 .2rem 0; color: var(--ip-text); }}
.ip-turn sup, .ip-marker {{ color: var(--ip-teal); font-weight:600; font-size:.82rem; }}
.ip-stats {{ font-family:'IBM Plex Mono',monospace; font-size:.85rem; color: var(--ip-muted); }}
.ip-abstain {{ border:1px solid var(--ip-border); border-radius:8px; padding:.8rem 1rem; background: var(--ip-panel); margin-top:.3rem; }}
.ip-abstain .t {{ font-size:1.05rem; }} .ip-abstain .d {{ color: var(--ip-muted); margin-top:.2rem; padding-left:1.7rem; }}
.ip-src {{ display:grid; grid-template-columns: 2rem 1fr; gap:.2rem .4rem; padding:.4rem 0 .6rem 0; border-bottom:1px solid var(--ip-border); }}
.ip-src .fn {{ font-family:'IBM Plex Mono',monospace; font-weight:600; word-break: break-all; }}
.ip-src .m {{ color: var(--ip-teal); font-weight:600; font-family:'IBM Plex Mono',monospace; }}
.ip-src .meta {{ color: var(--ip-muted); }}
.ip-chunk {{ color: var(--ip-muted); line-height:1.65; font-size:1.02rem; white-space: pre-wrap; }}
.ip-chunk mark {{ background: var(--ip-teal-bg); color: var(--ip-text); border-left: 3px solid var(--ip-teal); padding: .1rem .2rem; display: inline; }}
.ip-metarow {{ display:flex; flex-wrap:wrap; gap:0; border-bottom:1px solid var(--ip-border); padding-bottom:.6rem; margin-bottom:.8rem; }}
.ip-metarow div {{ padding: 0 .8rem; border-left:1px solid var(--ip-border); }} .ip-metarow div:first-child {{ border-left:0; padding-left:0; }}
.ip-metarow .k {{ color: var(--ip-muted); font-size:.85rem; }} .ip-metarow .v {{ font-family:'IBM Plex Mono',monospace; font-size:.95rem; }}
.ip-kv {{ display:grid; grid-template-columns: 11rem 1fr; border-bottom:1px solid var(--ip-border); padding:.45rem 0; align-items: start; }}
.ip-kv .k {{ font-weight:500; }} .ip-kv .v {{ font-family:'IBM Plex Mono',monospace; word-break: break-all; }}
.ip-banner {{ border-radius:6px; padding:.35rem .8rem; margin:-.4rem 0 .2rem 0; font-size:.86rem; }}
.ip-banner.offline {{ background: var(--ip-warning-bg); color: var(--ip-text); border:1px solid var(--ip-warning); }}
.ip-banner.error {{ background: var(--ip-error-bg); color: var(--ip-text); border:1px solid var(--ip-error); }}
.ip-report h1 {{ font-size:1.6rem; }} .ip-report h2 {{ font-size:1.3rem; border-top:1px solid var(--ip-border); padding-top:.6rem; margin-top:1rem; }}
.ip-link {{ color: var(--ip-teal) !important; text-decoration: underline; font-weight: 500; }}
.ip-rowlink {{ color: var(--ip-text) !important; text-decoration: none; }} .ip-rowlink:hover {{ color: var(--ip-teal) !important; text-decoration: underline; }}
.ip-crumblink {{ color: var(--ip-text) !important; text-decoration: none; }} .ip-crumblink:hover {{ color: var(--ip-teal) !important; }}
.ip-meterbox {{ position: relative; padding-bottom: 1.1rem; }}
.ip-steps .ip-step:last-child, .ip-steps details:last-child .ip-step {{ border-bottom: 0; }}
details.ip-stepd > summary {{ list-style: none; cursor: pointer; }} details.ip-stepd > summary::-webkit-details-marker {{ display:none; }}
details.ip-stepd > summary .dur::after {{ content: " ⌄"; color: var(--ip-muted); }} details.ip-stepd[open] > summary .dur::after {{ content: " ⌃"; }}
.ip-sql {{ font-family:"IBM Plex Mono",monospace;  background: var(--ip-code); border:1px solid var(--ip-border); border-radius:6px; padding:.7rem .9rem; margin:.4rem 0 .6rem 2.2rem; font-size:.86rem; white-space: pre-wrap; color: var(--ip-text); max-height: 260px; overflow:auto; }}
.ip-tocwrap {{ display:flex; flex-direction:column; gap:.15rem; }}
.ip-toc {{ color: var(--ip-text) !important; text-decoration:none !important; padding:.35rem .7rem; border-left:3px solid transparent; font-size:1rem; }}
.ip-toc.active, .ip-toc:hover {{ color: var(--ip-teal) !important; border-left-color: var(--ip-teal); font-weight:600; }}
.ip-grid2 {{ display:grid; grid-template-columns: 1fr 1fr; gap: 0 2rem; }} .ip-grid2 > .r {{ border-left:1px solid var(--ip-border); padding-left:1.6rem; }}
.ip-kv2 {{ display:grid; grid-template-columns: 12rem 1fr; padding:.5rem 0; border-bottom:1px solid var(--ip-border); align-items:center; }}
.ip-kv2:last-child {{ border-bottom:0; }} .ip-kv2 .v {{ font-family:'IBM Plex Mono',monospace; word-break: break-word; }}
.st-key-askmain_dim {{ opacity: .45; pointer-events: none; filter: saturate(.6); }}
.st-key-ask_conv {{ height: calc(100vh - 25rem); min-height: 18rem; overflow-y: auto; flex-wrap: nowrap; padding-right: .4rem; }}
.st-key-ask_conv > * {{ flex-shrink: 0; }}
.st-key-ask_scroll {{ display: none; }}
.st-key-ask_side {{ position: sticky; top: 1rem; max-height: calc(100vh - 8rem); overflow-y: auto; flex-wrap: nowrap; padding-right: .4rem; }}
.st-key-ask_side > * {{ flex-shrink: 0; }}
.st-key-theme_toggle button {{ min-height: 2.3rem; padding: .3rem .55rem; }}
.ip-strike {{ text-decoration: line-through; color: var(--ip-muted); }}
.ip-legend {{ text-align:center; color: var(--ip-muted); font-size: .9rem; }}
div[data-testid="stVerticalBlockBorderWrapper"] {{ background: var(--ip-panel); }}
.stButton > button[kind="primary"], .stFormSubmitButton > button[kind="primaryFormSubmit"], .stDownloadButton > button[kind="primary"] {{ color: {p['on_teal']} !important; font-weight: 600; }}
.st-key-reject button, .st-key-reject_confirm button {{ color: var(--ip-error) !important; border-color: var(--ip-error) !important; }}
.st-key-navcollapse button {{ border: 0; }}
.stElementContainer:has(> .stMarkdown style), .stElementContainer:has(style:only-child) {{ display:none; }}
[data-testid="stSidebar"] a[data-testid="stPageLink-NavLink"] p {{ font-size: 1.08rem; }}
[data-testid="stSidebar"] a[data-testid="stPageLink-NavLink"] [data-testid="stIconMaterial"] {{ font-size: 1.35rem; color: var(--ip-text); }}
[data-testid="stSidebar"] a[data-testid="stPageLink-NavLink"] {{ background: transparent !important; padding: .35rem .35rem; margin-left: .2rem; }}
[data-testid="stSidebar"] a[data-testid="stPageLink-NavLink"]:hover p {{ color: var(--ip-teal); }}
[data-testid="stSidebar"] [data-testid="stVerticalBlock"] {{ gap: .25rem; }}
.ip-navactive a[data-testid="stPageLink-NavLink"] p, .ip-navactive a [data-testid="stIconMaterial"] {{ color: var(--ip-teal) !important; font-weight: 600; }}
.ip-tablewrap {{ display:flex; flex-direction:column; }}
.ip-hr2 {{ border:0; border-top:1px solid var(--ip-border); margin:.5rem 0 .6rem 0; }}
.stButton button p, .stDownloadButton button p, [data-testid="stPopover"] button p {{ font-size: 1rem; }}
[class*="st-key-na_ex_"] button p {{ text-decoration: underline; color: var(--ip-text); font-size: .98rem; white-space: nowrap; }}
[class*="st-key-na_ex_"] button:hover p {{ color: var(--ip-teal); }}
.st-key-na_ds {{ border: 2px solid var(--ip-teal) !important; border-radius: 8px; padding: .55rem .8rem !important; background: var(--ip-panel); }}
[data-testid="stBaseButton-segmented_controlActive"] {{ background: var(--ip-teal) !important; border-color: var(--ip-teal) !important; }}
[data-testid="stBaseButton-segmented_controlActive"] p, [data-testid="stBaseButton-segmented_controlActive"] {{ color: {p['on_teal']} !important; }}
[data-testid="stBaseButton-pillsActive"] {{ background: var(--ip-teal) !important; border-color: var(--ip-teal) !important; }}
[data-testid="stBaseButton-pillsActive"] p {{ color: {p['on_teal']} !important; }}
.ip-navhead {{ margin-bottom: .3rem !important; }}
.ip-table th, .ip-table td {{ border-left: 0 !important; border-right: 0 !important; border-top: 0 !important; }}
.ip-table td.num, .ip-table th.num {{ white-space: nowrap; }}
.ip-table tr:last-child td {{ border-bottom: 0; }}
.st-key-preview_card h1 {{ font-size: 1.55rem !important; padding-top: .2rem; }} .st-key-preview_card h2 {{ font-size: 1.25rem !important; }}
.st-key-preview_card h3 {{ font-size: 1.1rem !important; }} .st-key-preview_card li, .st-key-preview_card p {{ font-size: .97rem; }}
.st-key-report_body h3 {{ font-size: 1.35rem !important; padding: .1rem 0 .3rem 0 !important; }}
.st-key-report_body hr {{ margin: .6rem 0 !important; }}
:focus-visible {{ outline: 2px solid var(--ip-teal) !important; outline-offset: 2px; }}
@media (max-width: 768px) {{ .ip-grid2 {{ grid-template-columns: 1fr; }} .ip-grid2 > .r {{ border-left:0; padding-left:0; }} .ip-step {{ grid-template-columns: 1.6rem 1fr; }} .ip-step .tool, .ip-step .dur {{ display:none; }} .ip-kv {{ grid-template-columns: 1fr; }} }}
</style>
"""
