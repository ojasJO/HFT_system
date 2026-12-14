"""Per-machine skins. Each node of the network runs different software, so each screen gets the look of
that kind of software instead of one shared dashboard style:

  term     feed / relay hosts: a tmux session over ssh (daemon console + admin shell)
  nms      ops status board: a classic network monitoring status page
  desk     exchange market operations and the institutional EMS: a Windows desktop application
  web      retail clients: a broker's web trading app
  quant    HFT strategies: the firm's own dense engineering console

`use(name)` injects the skin's CSS for the page being drawn (only one page is drawn per run, so skins
never mix). The small html builders below are shared by the views.
"""
import html

import streamlit as st

MONO = 'Consolas, "Cascadia Mono", "DejaVu Sans Mono", monospace'

TERM = f"""
[data-testid="stMain"], [data-testid="stAppViewContainer"] {{background:#0c0c0c !important;}}
.term {{background:#0c0c0c; color:#cccccc; font-family:{MONO}; font-size:12.5px; line-height:1.36;
    white-space:pre; overflow:hidden; padding:2px 4px;}}
.term .g {{color:#16c60c;}} .term .r {{color:#e74856;}} .term .y {{color:#f9f1a5;}} .term .c {{color:#61d6d6;}}
.term .b {{color:#3b78ff;}} .term .w {{color:#f2f2f2;}} .term .d {{color:#767676;}} .term .m {{color:#c586c0;}}
.term .inv {{background:#cccccc; color:#0c0c0c;}}
.tmux {{font-family:{MONO}; font-size:12.5px; white-space:pre; padding:0 4px; color:#000; overflow:hidden;}}
.pane-sep {{border-left:1px solid #3a3a3a; height:100%;}}
[data-testid="stMain"] [data-testid="stTextInput"] input {{background:#0c0c0c !important; color:#f2f2f2 !important;
    font-family:{MONO} !important; font-size:12.5px !important; border:none !important; padding:0 4px !important;
    caret-color:#cccccc;}}
[data-testid="stMain"] [data-testid="stTextInput"] div[data-baseweb] {{background:#0c0c0c !important;
    border:none !important; border-radius:0 !important;}}
[data-testid="stMain"] [data-testid="stForm"] {{border:none !important; padding:0 !important;}}
[data-testid="stMain"] [data-testid="stFormSubmitButton"] {{display:none;}}
[data-testid="stMain"] [data-testid="stVerticalBlock"] {{gap:0 !important;}}
[data-testid="stMain"] [data-testid="stHorizontalBlock"] {{gap:0 !important;}}
[data-testid="stMain"] [data-testid="stColumn"]:nth-child(2) {{border-left:1px solid #3a3a3a; padding-left:6px;}}
"""

NMS = """
[data-testid="stMain"], [data-testid="stAppViewContainer"] {background:#ffffff !important;}
.nms {font-family:Arial, Helvetica, sans-serif; font-size:12px; color:#000;}
.nms a {color:#000080;}
.nms .hdr {display:flex; justify-content:space-between; align-items:flex-end; border-bottom:1px solid #999;
    padding-bottom:4px; margin-bottom:6px;}
.nms .title {font-size:16px; font-weight:bold;}
.nms .sub {font-size:11px; color:#333; line-height:1.4;}
.nms .sect {font-size:13px; font-weight:bold; margin:10px 0 3px 0;}
.nms table {border-collapse:collapse; width:100%;}
.nms th {background:#d0d0d0; border:1px solid #a0a0a0; font-size:11.5px; text-align:left; padding:2px 5px;}
.nms td {border:1px solid #c8c8c8; padding:2px 5px; font-size:11.5px; vertical-align:top;}
.nms tr:nth-child(odd) td {background:#f4f4f4;}
.nms td.OK {background:#88d066 !important; font-weight:bold; text-align:center;}
.nms td.WARNING {background:#ffff00 !important; font-weight:bold; text-align:center;}
.nms td.CRITICAL {background:#f88888 !important; font-weight:bold; text-align:center;}
.nms td.PENDING {background:#c0c0c0 !important; font-weight:bold; text-align:center;}
.nms .totals td {text-align:center; font-weight:bold; min-width:70px;}
.nms .mono {font-family:"Courier New", monospace; font-size:11.5px;}
"""

DESK = """
[data-testid="stMain"], [data-testid="stAppViewContainer"] {background:#6d8299 !important;}
.block-container {padding-top:0.5rem !important;}
.desk {font-family:"Segoe UI", Tahoma, sans-serif; font-size:12px; color:#000;}
.win-title {background:#1f3f6c; color:#fff; font:600 12.5px "Segoe UI", Tahoma, sans-serif; padding:5px 8px;
    display:flex; justify-content:space-between;}
.win-title .btns {letter-spacing:10px; font-weight:400;}
.win-menu {background:#f0f0f0; font:12px "Segoe UI", Tahoma, sans-serif; padding:3px 6px; border-bottom:1px solid #d8d8d8;}
.win-menu span {margin-right:16px;} .win-menu u {text-decoration:underline;}
.desk-pane {background:#f0f0f0; border:1px solid #a8a8a8; padding:0; margin:0; overflow-x:auto;}
.desk-cap {background:linear-gradient(#fbfbfb, #e6e6e6); border-bottom:1px solid #b8b8b8; padding:2px 6px;
    font:600 11.5px "Segoe UI", Tahoma, sans-serif; color:#222;}
.grid {border-collapse:collapse; width:100%; background:#fff; font:12px "Segoe UI", Tahoma, sans-serif;}
.grid th {background:linear-gradient(#ffffff, #ececec); border:1px solid #c5c5c5; border-top:none; font-weight:400;
    color:#222; padding:2px 6px; text-align:right; white-space:nowrap;}
.grid td {border:1px solid #e3e3e3; padding:1px 6px; text-align:right; white-space:nowrap;}
.grid .l {text-align:left;}
.grid tr.sel td {background:#cce8ff;}
.grid .num {font-family:Consolas, monospace;}
.grid .bid {color:#0645ad;} .grid .ask {color:#b00000;} .grid .pos {color:#007a00;} .grid .neg {color:#c00000;}
.grid .gr {color:#777;} .grid .bold {font-weight:600;}
.grid .bk {background:#fff4c2;} .grid .bad {background:#ffd6d6;} .grid .good {background:#d9f5d9;}
.scroll {overflow-y:auto; background:#fff;}
.statusbar {display:flex; gap:2px; background:#f0f0f0; border-top:1px solid #a8a8a8; padding:2px;
    font:11.5px "Segoe UI", Tahoma, sans-serif;}
.statusbar, .desk, .desk-pane, .grid {color:#000;}
.statusbar span {border:1px solid; border-color:#a0a0a0 #fff #fff #a0a0a0; padding:1px 8px;}
.desk-kv td {padding:1px 6px; font:12px "Segoe UI", Tahoma, sans-serif;}
.desk-kv td:first-child {color:#444;}
.desk-kv td:last-child {font-family:Consolas, monospace; text-align:right;}
[data-testid="stMain"] .stButton button {background:linear-gradient(#fdfdfd, #e3e3e3) !important; color:#000 !important;
    border:1px solid #9c9c9c !important; border-radius:2px !important; min-height:24px !important; padding:0 10px !important;}
[data-testid="stMain"] .stButton button p {font:12px "Segoe UI", Tahoma, sans-serif !important; color:#000 !important;}
[data-testid="stMain"] .stButton button:hover {background:linear-gradient(#eaf6fd, #d9f0fc) !important; border-color:#3c7fb1 !important;}
[data-testid="stMain"] [data-testid="stWidgetLabel"] p {color:#000 !important; font:12px "Segoe UI", Tahoma, sans-serif !important;}
[data-testid="stMain"] div[data-baseweb="select"] > div, [data-testid="stMain"] div[data-baseweb="input"],
[data-testid="stMain"] [data-testid="stNumberInputContainer"] {background:#fff !important; border-radius:0 !important;
    border-color:#7a7a7a !important; color:#000 !important;}
[data-testid="stMain"] input {color:#000 !important; background:#fff !important; font:12px "Segoe UI", Tahoma, sans-serif !important;}
[data-testid="stMain"] div[data-baseweb="select"] * {color:#000 !important;}
[data-testid="stMain"] div[data-baseweb="select"] div {background-color:#fff !important;}
[data-testid="stMain"] [data-testid="stSelectbox"] div {background-color:#fff !important; color:#000 !important;}
[data-testid="stMain"] [data-testid="stSelectbox"] svg {fill:#000 !important; color:#000 !important;}
[data-testid="stMain"] [data-testid="stNumberInputStepUp"], [data-testid="stMain"] [data-testid="stNumberInputStepDown"]
    {background:#e8e8e8 !important; color:#000 !important;}
[data-testid="stMain"] div[role="radiogroup"] {gap:0 !important;}
[data-testid="stMain"] div[role="radiogroup"] label {background:#e4e4e4; border:1px solid #a8a8a8; border-bottom:none;
    border-radius:0; padding:2px 12px !important; margin:0 !important;}
[data-testid="stMain"] div[role="radiogroup"] label p {color:#000 !important; font:12px "Segoe UI", Tahoma, sans-serif !important;}
[data-testid="stMain"] [data-testid="stRadioOption"][data-selected="true"] {background:#fff; border-color:#a8a8a8;}
[data-testid="stMain"] [data-testid="stRadioOption"][data-selected="true"] p {font-weight:600 !important; color:#000 !important;}
[data-testid="stMain"] [data-testid="stVerticalBlock"] {gap:0.35rem !important;}
.dlg {background:#f0f0f0; border:1px solid #a8a8a8; padding:4px 8px 8px 8px;}
.dlg legend, .grpcap {font:600 11.5px "Segoe UI", Tahoma, sans-serif; color:#003399; margin:6px 0 0 0;}
"""

WEB = """
[data-testid="stMain"], [data-testid="stAppViewContainer"] {background:#f5f6f8 !important;}
.block-container {padding-top:0 !important;}
.web {font-family:-apple-system, "Segoe UI", Roboto, Helvetica, Arial, sans-serif; color:#444; font-size:13px;}
.web-nav {display:flex; align-items:center; justify-content:space-between; background:#fff; border-bottom:1px solid #e6e6e6;
    padding:9px 18px; margin:0 -1rem 8px -1rem;}
.web-nav .logo {font-weight:700; font-size:17px; color:#222; letter-spacing:-.3px;}
.web-nav .logo i {color:#e8590c; font-style:normal;}
.web-nav .idx {font-size:12px; color:#666; margin-left:26px;} .web-nav .idx b {color:#222; font-weight:600; margin-right:4px;}
.web-nav .menu span {margin-left:22px; color:#666; font-size:13px;} .web-nav .menu span.on {color:#e8590c;}
.web-nav .acct {font-size:12px; color:#666; margin-left:22px; border-left:1px solid #e6e6e6; padding-left:14px;}
.card {background:#fff; border:1px solid #e6e6e6; border-radius:3px;}
.card h4 {font-size:13px; font-weight:600; color:#333; margin:0; padding:9px 12px; border-bottom:1px solid #eee;}
.wl {width:100%; border-collapse:collapse;}
.wl td {padding:8px 12px; border-bottom:1px solid #f0f0f0; font-size:13px;}
.wl td.r {text-align:right; font-variant-numeric:tabular-nums;}
.wl .sym {color:#333;} .wl .ex {font-size:10px; color:#999; margin-left:4px;}
.up {color:#2e9e5b !important;} .down {color:#e25f5b !important;} .mut {color:#999 !important;}
.tbl {width:100%; border-collapse:collapse; font-size:12.5px;}
.tbl th {color:#999; font-weight:400; text-align:right; padding:7px 10px; border-bottom:1px solid #eee; font-size:12px;}
.tbl td {text-align:right; padding:7px 10px; border-bottom:1px solid #f3f3f3; font-variant-numeric:tabular-nums; color:#444;}
.tbl .l {text-align:left;}
.tag {font-size:10.5px; padding:1px 5px; border-radius:2px; text-transform:uppercase;}
.tag.buy {background:#e8f0fe; color:#4184f3;} .tag.sell {background:#fdecea; color:#e25f5b;}
.tag.ok {background:#e7f5ec; color:#2e9e5b;} .tag.open {background:#fff4e5; color:#e8590c;} .tag.rej {background:#fdecea; color:#e25f5b;}
.tag.can {background:#f1f1f1; color:#888;}
.big {font-size:22px; color:#333; font-weight:300;} .lbl {font-size:11.5px; color:#999;}
.funds {display:flex; gap:34px; padding:10px 14px;}
[data-testid="stMain"] [data-testid="stWidgetLabel"] p {color:#666 !important; font-size:12px !important;}
[data-testid="stMain"] div[data-baseweb="select"] > div, [data-testid="stMain"] div[data-baseweb="input"],
[data-testid="stMain"] [data-testid="stNumberInputContainer"] {background:#fff !important; border-color:#ddd !important;
    border-radius:3px !important;}
[data-testid="stMain"] input {color:#333 !important; background:#fff !important;}
[data-testid="stMain"] div[data-baseweb="select"] * {color:#333 !important;}
[data-testid="stMain"] div[data-baseweb="select"] div {background-color:#fff !important;}
[data-testid="stMain"] [data-testid="stSelectbox"] div {background-color:#fff !important; color:#333 !important;}
[data-testid="stMain"] [data-testid="stSelectbox"] svg {fill:#333 !important; color:#333 !important;}
[data-testid="stMain"] [data-testid="stNumberInputStepUp"], [data-testid="stMain"] [data-testid="stNumberInputStepDown"]
    {background:#f5f5f5 !important; color:#333 !important;}
[data-testid="stMain"] .stButton button {background:#fff !important; color:#444 !important; border:1px solid #ddd !important;
    border-radius:3px !important;}
[data-testid="stMain"] .stButton button p {color:#444 !important; font-size:12.5px !important;}
[data-testid="stMain"] .stButton button[kind="primary"] {background:#4184f3 !important; border-color:#4184f3 !important;}
[data-testid="stMain"] .stButton button[kind="primary"] p {color:#fff !important; font-weight:600;}
.sellmode [data-testid="stMain"] .stButton button[kind="primary"] {background:#ff5722 !important;}
[data-testid="stMain"] div[role="radiogroup"] {gap:0 !important;}
[data-testid="stMain"] div[role="radiogroup"] label {background:#fff; border:1px solid #ddd; border-radius:0;
    padding:3px 14px !important; margin:0 0 0 -1px !important;}
[data-testid="stMain"] div[role="radiogroup"] label p {color:#666 !important; font-size:12.5px !important;}
[data-testid="stMain"] [data-testid="stRadioOption"][data-selected="true"] {background:#4184f3; border-color:#4184f3;}
[data-testid="stMain"] [data-testid="stRadioOption"][data-selected="true"] p {color:#fff !important;}
[data-testid="stMain"] [data-testid="stToggle"] p {color:#444 !important;}
"""

QUANT = f"""
[data-testid="stMain"], [data-testid="stAppViewContainer"] {{background:#101010 !important;}}
.block-container {{padding-top:0.4rem !important;}}
[data-testid="stMain"] [data-testid="stVerticalBlock"] {{gap:4px !important;}}
[data-testid="stMain"] [data-testid="stHorizontalBlock"] {{gap:4px !important;}}
.q {{font-family:{MONO}; font-size:12px; color:#c8c8c8;}}
.qbar {{display:flex; justify-content:space-between; align-items:center; background:#1b1b1b; border:1px solid #2e2e2e;
    padding:3px 8px; font-family:{MONO}; font-size:12px; color:#9d9d9d; white-space:nowrap;}}
.qbar b {{color:#e8e8e8; font-weight:600;}}
.qbar .st {{padding:0 6px; color:#000; font-weight:700;}}
.qp {{background:#161616; border:1px solid #2a2a2a; overflow:hidden; min-width:0;}}
.q > div {{min-width:0;}}
.qp .qh {{background:#202020; border-bottom:1px solid #2a2a2a; padding:2px 6px; font:11.5px "Segoe UI", sans-serif;
    color:#a0a0a0; display:flex; justify-content:space-between;}}
.qp .qh i {{font-style:normal; color:#6a6a6a;}}
.qp .qb {{padding:3px 6px; overflow:hidden;}}
.qt {{border-collapse:collapse; width:100%; font-family:{MONO}; font-size:11.5px;}}
.qt th {{color:#7d7d7d; font-weight:400; text-align:right; padding:1px 5px; border-bottom:1px solid #2c2c2c; white-space:nowrap;}}
.qt td {{text-align:right; padding:0 5px; white-space:nowrap; color:#d2d2d2; line-height:1.45;}}
.qt .l {{text-align:left;}}
.qt tr.hl td {{background:#22303c;}}
.qt td.ourb {{background:#12351f; color:#7ee2a0;}} .qt td.oura {{background:#3d1717; color:#f19a9a;}}
.qt td.mkb {{color:#5fb3f0;}} .qt td.mka {{color:#f07b7b;}}
.qt tr.mid td {{border-top:1px dashed #444;}}
.q .g, .qt .g {{color:#4cc27a;}} .q .r, .qt .r {{color:#ef5f5f;}} .q .a, .qt .a {{color:#e0b341;}} .q .d, .qt .d {{color:#6c6c6c;}}
.q .w, .qt .w {{color:#f0f0f0;}} .q .c, .qt .c {{color:#5fb3f0;}}
.qpre {{font-family:{MONO}; font-size:11.5px; line-height:1.4; white-space:pre; color:#c8c8c8; overflow:hidden;}}
.qlog {{font-family:{MONO}; font-size:11.5px; line-height:1.42; white-space:pre; color:#c8c8c8; overflow-y:auto; overflow-x:hidden;}}
[data-testid="stMain"] .stButton button {{background:#262626 !important; border:1px solid #3c3c3c !important; border-radius:0 !important;
    min-height:24px !important; padding:0 8px !important;}}
[data-testid="stMain"] .stButton button p {{color:#d8d8d8 !important; font:12px {MONO} !important;}}
[data-testid="stMain"] .stButton button:hover {{border-color:#6a6a6a !important;}}
[data-testid="stMain"] .stButton button[kind="primary"] {{background:#5a1d1d !important; border-color:#8a2c2c !important;}}
[data-testid="stMain"] [data-testid="stWidgetLabel"] p {{color:#8a8a8a !important; font:11.5px {MONO} !important;}}
[data-testid="stMain"] div[data-baseweb="select"] > div, [data-testid="stMain"] div[data-baseweb="input"],
[data-testid="stMain"] [data-testid="stNumberInputContainer"] {{background:#1a1a1a !important; border-radius:0 !important;
    border-color:#3a3a3a !important;}}
[data-testid="stMain"] input {{font:12px {MONO} !important; color:#e0e0e0 !important;}}
[data-testid="stMain"] div[role="radiogroup"] {{gap:0 !important;}}
[data-testid="stMain"] div[role="radiogroup"] label {{background:#1b1b1b; border:1px solid #2e2e2e; border-radius:0;
    padding:0 9px !important; margin:0 0 0 -1px !important;}}
[data-testid="stMain"] div[role="radiogroup"] label p {{color:#9a9a9a !important; font:11.5px {MONO} !important;}}
[data-testid="stMain"] [data-testid="stRadioOption"][data-selected="true"] {{background:#2b2b2b; border-color:#555;}}
[data-testid="stMain"] [data-testid="stRadioOption"][data-selected="true"] p {{color:#f0f0f0 !important;}}
"""

# ui.CSS sets a sans font on every div / span; text inside these blocks must keep its block's font
COMMON = """
.term *, .tmux *, .q *, .qpre *, .qlog *, .qt *, .qbar * {font-family:inherit !important;}
.nms *, .web * {font-family:inherit;}
"""

SKINS = {"term": TERM, "nms": NMS, "desk": DESK, "web": WEB, "quant": QUANT}


def use(name):
    st.markdown(f"<style>{COMMON}{SKINS[name]}</style>", unsafe_allow_html=True)


def e(x):
    return html.escape(str(x))


def span(text, cls=""):
    return f'<span class="{cls}">{e(text)}</span>' if cls else e(text)


def rows_table(cols, rows, cls, left=(0,), raw=False):
    """Plain html table. A cell is text or (text, css_class). raw=True: cell text is already html."""
    h = "".join(f'<th class="{"l" if i in left else ""}">{e(c)}</th>' for i, c in enumerate(cols))
    body = []
    for r in rows:
        trc = ""
        if isinstance(r, dict):                      # {"cells": [...], "cls": "sel"}
            trc, r = r.get("cls", ""), r["cells"]
        tds = []
        for i, c in enumerate(r):
            text, cl = c if isinstance(c, tuple) else (c, "")
            cl = f'{cl} {"l" if i in left else ""}'.strip()
            tds.append(f'<td class="{cl}">{text if raw else e(text)}</td>')
        body.append(f'<tr class="{trc}">' + "".join(tds) + "</tr>")
    return f'<table class="{cls}"><tr>{h}</tr>{"".join(body)}</table>'
