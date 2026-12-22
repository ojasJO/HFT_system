"""Look & feel of the HFTSIM ops console.

Identity: dark slate "network operations" console. Every node type has its own signal colour
(feed teal, relay violet, exchange yellow, HFT sky blue, retail orange) and every panel carries a thin
stripe of the colour of the node it belongs to, so you always know whose data you are looking at.
Labels are set in a sans font, numbers in a monospaced one so columns line up.
"""
import html
from datetime import datetime

import numpy as np
import streamlit as st

from hftsim import config

BG, PANEL, LINE = "#0b0f17", "#111827", "#1f2937"
TXT, DIM, WHT = "#cbd5e1", "#64748b", "#f1f5f9"
UP, DN, ACC = "#34d399", "#f87171", "#5eead4"
NODE_COL = {"feed": "#2dd4bf", "relay": "#a78bfa", "exchange": "#facc15", "hft": "#38bdf8",
            "retail": "#fb923c", "system": "#94a3b8"}
AGENT_COL = {"hft_mm": "#38bdf8", "hft_latarb": "#818cf8", "hft_statarb": "#e879f9",
             "retail_momo": "#fbbf24", "retail_dips": "#fb923c", "inst_twap": "#fda4af", "retail_arb": "#a3e635", "EXT": "#6b7280"}
KIND_COL = {"hft": NODE_COL["hft"], "retail": NODE_COL["retail"]}
AMB = ACC   # name kept for the analytics screens: "accent"

MONO = '"Cascadia Mono", "JetBrains Mono", Consolas, monospace'
SANS = '"Segoe UI", "Inter", system-ui, sans-serif'

CSS = f"""
<style>
[data-testid="stHeader"], [data-testid="stToolbar"], footer {{display:none !important;}}
.block-container {{padding:0.6rem 1rem 0 1rem !important; max-width:100% !important;}}
[data-testid="stVerticalBlock"] {{gap:0.5rem !important;}}
[data-testid="stHorizontalBlock"] {{gap:0.6rem !important;}}
div[data-stale="true"] {{opacity:1 !important; transition:none !important;}}
html, body, p, div, span, label, button, input {{font-family:{SANS};}}
[data-testid="stSidebar"] {{background:#1e1e1e; border-right:1px solid #333; min-width:215px !important;
    max-width:215px !important;}}
[data-testid="stSidebarUserContent"] {{padding-top:0.8rem !important;}}
[data-testid="stSidebar"] button {{justify-content:flex-start !important; border:none !important;
    background:transparent !important; padding:2px 10px !important; min-height:28px !important;}}
[data-testid="stSidebar"] button > div {{justify-content:flex-start !important; width:100%;}}
[data-testid="stSidebar"] button {{border-radius:0 !important; padding-left:22px !important; min-height:23px !important;}}
[data-testid="stSidebar"] button p {{font:12.5px {MONO} !important; color:#c8c8c8 !important; white-space:nowrap;}}
[data-testid="stSidebar"] [data-testid="stMarkdownContainer"] {{margin:0 !important;}}
[data-testid="stSidebar"] button:hover {{background:#2a2d2e !important;}}
[data-testid="stSidebar"] button[kind="primary"] {{background:#04395e !important;}}
[data-testid="stSidebar"] button[kind="primary"] p {{color:#fff !important;}}
[data-testid="stSidebar"] [data-testid="stVerticalBlock"] {{gap:0.05rem !important;}}
.navh {{font:12px {MONO}; color:#8c8c8c; margin:8px 0 1px 8px;}}
.navh:before {{content:"v "; color:#6c6c6c;}}
.brand {{font:11px "Segoe UI", sans-serif; color:#bbb; padding:0 8px 4px 8px; text-transform:uppercase; letter-spacing:.5px;}}
.brandsub {{font-size:11px; color:{DIM}; padding:0 10px 4px 10px;}}

.panel {{background:{PANEL}; border:1px solid {LINE}; border-radius:0; overflow:hidden;}}
.ph {{padding:5px 10px 3px 10px; display:flex; justify-content:space-between; align-items:baseline;}}
.ph .t {{font-size:11.5px; color:#9aa3ad; font-weight:600;}}
.ph .r {{font-size:11px; color:{DIM};}}
.pb {{padding:2px 10px 7px 10px; font-size:12.5px; color:{TXT};}}
table.t {{width:100%; border-collapse:collapse; font-size:12px; font-family:{MONO};}}
table.t th {{color:{DIM}; font-family:{SANS}; font-weight:600; font-size:10.5px; letter-spacing:.6px;
    text-transform:uppercase; text-align:right; padding:3px 6px; border-bottom:1px solid {LINE};}}
table.t td {{text-align:right; padding:2px 6px; white-space:nowrap; border-bottom:1px solid #151d2b;}}
table.t .l {{text-align:left;}}
.up {{color:{UP};}} .dn {{color:{DN};}} .amb {{color:{ACC};}} .dim {{color:{DIM};}} .w {{color:{WHT};}}
.cy {{color:{NODE_COL['hft']};}} .ye {{color:{NODE_COL['retail']};}} .b {{font-weight:700;}}
.note {{font-size:12.5px; padding:2px 0 2px 12px; color:{TXT}; position:relative; line-height:1.45;}}
.note:before {{content:""; position:absolute; left:0; top:9px; width:5px; height:5px; border-radius:50%;
    background:var(--c, {ACC});}}
.mono {{font-family:{MONO};}}

.hero {{display:flex; justify-content:space-between; align-items:center; padding:8px 14px;
    background:linear-gradient(90deg, color-mix(in srgb, var(--c) 18%, {PANEL}) 0%, {PANEL} 55%);
    border:1px solid {LINE}; border-radius:8px;}}
.hero .name {{font-size:20px; font-weight:700; color:{WHT};}}
.hero .role {{font-size:12px; color:var(--c); letter-spacing:1.2px; text-transform:uppercase; font-weight:600;}}
.hero .meta {{font-size:12px; color:{DIM}; text-align:right; font-family:{MONO}; line-height:1.5;}}
.pill {{display:inline-block; padding:1px 9px; border-radius:10px; font-size:11px; font-weight:700;
    letter-spacing:.8px; margin-left:8px; vertical-align:middle;}}
.pill.on {{background:rgba(52,211,153,.15); color:{UP}; border:1px solid rgba(52,211,153,.4);}}
.pill.off {{background:rgba(248,113,113,.15); color:{DN}; border:1px solid rgba(248,113,113,.4);}}
.pill.warn {{background:rgba(250,204,21,.12); color:#facc15; border:1px solid rgba(250,204,21,.4);}}

.kpis {{display:grid; grid-template-columns:repeat(auto-fit, minmax(120px, 1fr)); gap:8px;}}
.kpi {{background:{PANEL}; border:1px solid {LINE}; border-radius:0; padding:6px 10px;}}
.kpi .k {{font-size:10px; color:{DIM}; letter-spacing:1px; text-transform:uppercase;}}
.kpi .v {{font-size:19px; font-family:{MONO}; color:{WHT}; line-height:1.3;}}
.kpi .s {{font-size:11px; color:{DIM}; font-family:{MONO};}}
.bar {{background:{LINE}; height:6px; border-radius:3px; overflow:hidden;}}
.bar div {{height:6px; border-radius:3px;}}
.flow {{display:flex; align-items:center; gap:6px; flex-wrap:wrap; font-size:12px; font-family:{MONO};}}
.step {{border:1px solid {LINE}; border-radius:5px; padding:3px 8px; background:#0d1320;}}
.arrow {{color:{DIM};}}

div[role="radiogroup"] {{gap:4px !important; flex-wrap:wrap;}}
div[role="radiogroup"] label {{background:{PANEL}; border:1px solid {LINE}; border-radius:5px;
    padding:1px 10px !important; margin:0 !important; min-height:0 !important;}}
[data-testid="stRadioOption"] > div > div:first-child {{display:none !important;}}
div[role="radiogroup"] label p {{font-size:12px !important; color:{TXT} !important;}}
[data-testid="stRadioOption"][data-selected="true"] {{border-color:{ACC}; background:#0f2a2a;}}
[data-testid="stRadioOption"][data-selected="true"] p {{color:{ACC} !important; font-weight:700;}}
[data-testid="stRadio"] > label {{display:none;}}
.stButton button {{border-radius:5px; font-size:12px;}}
[data-testid="stWidgetLabel"] p {{font-size:11.5px !important; color:{DIM} !important;}}
.log {{font-family:{MONO}; font-size:11.5px; line-height:1.5; background:#080b12; border:1px solid {LINE};
    border-radius:4px; padding:4px 6px; overflow-y:auto; overflow-x:hidden;}}
.log div {{white-space:nowrap; overflow:hidden; text-overflow:ellipsis;}}
.log span {{display:inline-block; vertical-align:top; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;}}
.tbar {{display:flex; justify-content:space-between; align-items:center; background:#0d1320;
    border:1px solid {LINE}; border-top:2px solid var(--c); border-radius:4px; padding:4px 10px; font-size:12px;}}
.tbar .app {{color:{WHT}; font-weight:700; letter-spacing:.4px; font-size:13.5px;}}
.tbar .app small {{color:var(--c); font-weight:600; letter-spacing:1px; margin-left:8px; font-size:11px;}}
.tbar .meta {{color:{DIM}; font-family:{MONO}; font-size:11.5px;}}
.tbar .meta b {{color:{TXT}; font-weight:600;}}
table.kv td {{text-align:left; padding:2px 6px;}}
table.kv td:first-child {{color:{DIM}; font-family:{SANS}; font-size:11px; letter-spacing:.5px; text-transform:uppercase;
    width:42%;}}
.topo {{font-family:{MONO}; font-size:12px; line-height:1.45; color:{DIM}; padding:4px 2px; white-space:nowrap;}}
</style>
"""


# ------------------------------------------------------------------ formatting
def esc(x):
    return html.escape(str(x))


def fmt(v, f="{:,.2f}", none="-"):
    return none if v is None else f.format(v)


def cls_sign(v, eps=0.0):
    if v is None:
        return "dim"
    return "up" if v > eps else "dn" if v < -eps else "w"


def dec(sym):
    return max(0, int(-np.floor(np.log10(config.SYMBOLS[sym]["tick"]))))


def px(sym, v):
    return fmt(v, f"{{:,.{dec(sym)}f}}")


def ts(ns, ms=True):
    s = datetime.fromtimestamp(ns / 1e9).strftime("%H:%M:%S.%f")
    return s[:-3] if ms else s[:-7]


def who(name):
    """Table cell for a participant name, in that participant's colour."""
    return (name, "", f"color:{AGENT_COL.get(name, '#aaa')}")


def side_cell(side, word=True):
    return (("BUY" if side == "B" else "SELL") if word else side, "up" if side == "B" else "dn")


# ------------------------------------------------------------------ building blocks
def _block(title, body, right, color):
    style = f' style="--c:{color}"' if color else ""
    return (f'<div class="panel"{style}><div class="ph"><span class="t">{esc(title)}</span>'
            f'<span class="r">{esc(right)}</span></div><div class="pb">{body}</div></div>')


def panel(title, body, right="", raw=False, color=None):
    """A titled box. raw=True renders with st.html (no markdown pass), for pre-formatted text where
    markdown would treat indented lines as code and eat the newlines."""
    h = _block(title, body, right, color)
    st.html(h) if raw else st.markdown(h, unsafe_allow_html=True)


def header(title, right="", color=None):
    st.markdown(f'<div class="panel" style="--c:{color or LINE}"><div class="ph"><span class="t">{esc(title)}</span>'
                f'<span class="r">{esc(right)}</span></div></div>', unsafe_allow_html=True)


def hero(name, role, color, status, meta_lines):
    """Banner at the top of a node's console: who it is, what it does, where it lives.
    status = (text, "on" | "off" | "warn")."""
    st.markdown(f'<div class="hero" style="--c:{color}"><div><div class="role">{esc(role)}</div>'
                f'<div class="name">{esc(name)}<span class="pill {status[1]}">{esc(status[0])}</span></div></div>'
                f'<div class="meta">{"<br>".join(meta_lines)}</div></div>', unsafe_allow_html=True)


def titlebar(app, module, color, status, meta):
    """Application title bar, like the top of a real ops tool: product / module ... host, pid, uptime.
    status = (text, "on" | "off" | "warn"); meta = list of (label, value)."""
    m = " &nbsp;·&nbsp; ".join(f"{esc(k)} <b>{esc(v)}</b>" for k, v in meta)
    st.markdown(f'<div class="tbar" style="--c:{color}"><span class="app">{esc(app)}<small>{esc(module)}</small>'
                f'<span class="pill {status[1]}">{esc(status[0])}</span></span><span class="meta">{m}</span></div>',
                unsafe_allow_html=True)


def kv(rows):
    """Two-column label / value table. rows: (label, value) or (label, value, css_class)."""
    body = "".join(f'<tr><td>{esc(r[0])}</td><td class="{r[2] if len(r) > 2 else ""}">{esc(r[1])}</td></tr>'
                   for r in rows)
    return f'<table class="t kv">{body}</table>'


def log(lines, height=260):
    """Scrolling log console. lines: list of rows; a row is a list of (text, width_in_chars, css_class)."""
    out = []
    for cols in lines:
        out.append("<div>" + "".join(f'<span class="{c}" style="width:{w}ch">{esc(t)}</span>' if w else
                                     f'<span class="{c}">{esc(t)}</span>' for t, w, c in cols) + "</div>")
    body = "".join(out) or '<div class="dim">-- no entries --</div>'
    return f'<div class="log" style="height:{height}px">{body}</div>'


def kpis(items):
    """items: (label, value, sub, css_class)"""
    cells = "".join(f'<div class="kpi"><div class="k">{esc(k)}</div><div class="v {c}">{v}</div>'
                    f'<div class="s">{s}</div></div>' for k, v, s, c in items)
    st.markdown(f'<div class="kpis">{cells}</div>', unsafe_allow_html=True)


def table(cols, rows, left=(0,)):
    """cols: header names. rows: lists of cells; a cell is text or (text, css_class[, extra_style])."""
    h = "".join(f'<th class="{"l" if i in left else ""}">{esc(c)}</th>' for i, c in enumerate(cols))
    body = []
    for r in rows:
        tds = []
        for i, c in enumerate(r):
            text, cl, sty = (c + ("",) * 2)[:3] if isinstance(c, tuple) else (c, "", "")
            cl = f'{cl} {"l" if i in left else ""}'.strip()
            tds.append(f'<td class="{cl}" style="{sty}">{esc(text)}</td>')
        body.append("<tr>" + "".join(tds) + "</tr>")
    return f'<table class="t"><tr>{h}</tr>{"".join(body)}</table>'


def notes(lines, color=None):
    style = f' style="--c:{color}"' if color else ""
    return "".join(f'<div class="note"{style}>{l}</div>' for l in lines if l)


def bar(pct, color):
    pct = max(0.0, min(100.0, pct))
    return f'<div class="bar"><div style="width:{pct:.1f}%;background:{color}"></div></div>'


def style_fig(fig, h=260, legend=True):
    fig.update_layout(template="plotly_dark", paper_bgcolor=PANEL, plot_bgcolor=PANEL, height=h,
                      font=dict(family=MONO, size=11, color="#94a3b8"),
                      margin=dict(l=46, r=10, t=8, b=26), showlegend=legend, hovermode="x unified",
                      legend=dict(orientation="h", y=1.0, yanchor="bottom", x=0, font=dict(size=10),
                                  bgcolor="rgba(0,0,0,0)"))
    fig.update_xaxes(gridcolor=LINE, zeroline=False, linecolor=LINE)
    fig.update_yaxes(gridcolor=LINE, zeroline=False, linecolor=LINE, side="right")
    return fig


def chart(fig, key, h=260, legend=True):
    st.plotly_chart(style_fig(fig, h, legend), width="stretch", key=key, config={"displayModeBar": False})
