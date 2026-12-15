"""Participant screens: what each kind of buyer / seller actually has on their desk.

  retail_momo, retail_dips   broker web app (watchlist, chart, positions, orders, order ticket). Every
                             price on it is what the client received through the relay, i.e. late.
  inst_twap                  execution management system (EMS) desktop app: parent orders worked by
                             the TWAP algo, child orders, fills, slippage against arrival price.
  hft_*                      the firm's own engineering console: latency percentiles and histogram,
                             order flow counters, risk, the strategy's internal state (quote ladder /
                             lead-lag signal board / pair z-scores), full order journal, decision log.

All participant data comes from the participant's own heartbeat (its view of quotes, orders, exec reports,
measured latencies, strategy internals) plus the exchange's record of it (P&L, positions, fills).
"""
from datetime import datetime

import plotly.graph_objects as go
import streamlit as st

import analytics as an
import collector
import skins
from hftsim import config
from skins import e, span, rows_table
from ui import px, fmt
from views_nodes import send, MACHINE, HOST, desk_chrome, desk_pane, status_bar, hms, args_text, uptime

C = collector.shared()
SYMS, LEAD = list(config.SYMBOLS), config.LEADER


def agent(name):
    return ((C.latest_tel() or {}).get("agents") or {}).get(name)


def eng(a):
    return (a or {}).get("eng") or {}


# ============================================================================ retail: broker web app
def web_nav(name, a, tel):
    opens = C.session_opens()
    view = (a or {}).get("view") or {}
    idx = ""
    for s in ("BTCUSDT", "ETHUSDT"):
        v = view.get(s)
        if v:
            m = (v[0] + v[1]) / 2
            chg = (m / opens.get(s, m) - 1) * 100
            idx += f'<span class="idx"><b>{s[:3]}</b>{px(s, m)} <span class="{"up" if chg >= 0 else "down"}">{chg:+.2f}%</span></span>'
    menu = "".join(f'<span class="{"on" if m == "Dashboard" else ""}">{m}</span>'
                   for m in ("Dashboard", "Orders", "Positions", "Funds", "Bots"))
    st.html(f'<div class="web"><div class="web-nav"><div><span class="logo">trade<i>box</i></span>{idx}</div>'
            f'<div class="menu">{menu}<span class="acct">{e(name.upper())} &middot; {e(MACHINE.get(name, ""))}</span>'
            f'</div></div></div>')


@st.fragment(run_every=1.0)
def web_top(name):
    web_nav(name, agent(name), C.latest_tel() or {})


@st.fragment(run_every=1.0)
def web_left(name):
    a = agent(name)
    if not a:
        st.html('<div class="web card" style="padding:14px">Connecting to broker...</div>')
        return
    view = a.get("view") or {}
    opens = C.session_opens()
    rows = ""
    for s in SYMS:
        v = view.get(s)
        if not v:
            continue
        m = (v[0] + v[1]) / 2
        chg = (m / opens.get(s, m) - 1) * 100
        cl = "up" if chg >= 0 else "down"
        rows += (f'<tr><td><span class="sym">{s[:-4]}</span><span class="ex">USDT</span></td>'
                 f'<td class="r {cl}">{chg:+.2f}%</td><td class="r {cl}">{px(s, m)}</td></tr>'
                 f'<tr><td colspan="3" style="padding-top:0; font-size:11px" class="mut">bid {px(s, v[0])} &nbsp; ask {px(s, v[1])}'
                 f' &nbsp; &middot; &nbsp; {v[2]:.0f} ms old</td></tr>')
    pos = a.get("pos") or {}
    marks = {s: (v[0] + v[1]) / 2 for s, v in view.items()}
    exposure = sum(abs(q) * marks.get(s, 0) for s, q in pos.items())
    st.html(f'<div class="web"><div class="card"><h4>Watchlist</h4><table class="wl">{rows}</table></div>'
            f'<div style="height:8px"></div><div class="card"><h4>Funds</h4><div class="funds">'
            f'<div><div class="lbl">Day P&amp;L</div><div class="big {"up" if a["pnl"] >= 0 else "down"}">{a["pnl"]:+,.2f}</div></div>'
            f'<div><div class="lbl">Charges</div><div class="big">{a["fees"]:,.2f}</div></div></div>'
            f'<div class="funds" style="padding-top:0"><div><div class="lbl">Exposure</div><div>{exposure:,.0f} USD</div></div>'
            f'<div><div class="lbl">Orders / trades</div><div>{a["n_orders"]:,} / {a["n_fills"]:,}</div></div>'
            f'<div><div class="lbl">Rejected</div><div>{a["n_rejects"]}</div></div></div></div></div>')


def light_fig(fig, h):
    fig.update_layout(template="plotly_white", height=h, margin=dict(l=8, r=54, t=6, b=24), showlegend=False,
                      paper_bgcolor="#fff", plot_bgcolor="#fff", font=dict(size=11, color="#666"),
                      xaxis_rangeslider_visible=False, hovermode="x")
    fig.update_xaxes(gridcolor="#f2f2f2", linecolor="#e6e6e6")
    fig.update_yaxes(gridcolor="#f2f2f2", side="right", linecolor="#e6e6e6")
    return fig


@st.fragment(run_every=1.0)
def web_center(name):
    a = agent(name)
    if not a:
        return
    view = a.get("view") or {}
    sym = st.radio("chart", SYMS, horizontal=True, key=f"{name}_chart", format_func=lambda s: s[:-4] + "/USDT",
                   label_visibility="collapsed")
    cd = an.candles(C.quotes_df(sym))
    fig = go.Figure(go.Candlestick(x=cd.index, open=cd.open, high=cd.high, low=cd.low, close=cd.close,
                                   increasing_line_color="#2e9e5b", decreasing_line_color="#e25f5b",
                                   increasing_fillcolor="#2e9e5b", decreasing_fillcolor="#e25f5b"))
    for p_ in [o[3] for o in a.get("orders") or [] if o[1] == sym and o[3]]:
        fig.add_hline(y=p_, line_dash="dot", line_color="#4184f3", line_width=1)
    st.plotly_chart(light_fig(fig, 300), width="stretch", key=f"{name}_cd", config={"displayModeBar": False})

    marks = {s: (v[0] + v[1]) / 2 for s, v in view.items()}
    rows = []
    for s, q in (a.get("pos") or {}).items():
        if abs(q) < 1e-12:
            continue
        avg, m = (a.get("avg_px") or {}).get(s), marks.get(s)
        pl = (m - avg) * q if avg and m else None
        chg = (m / avg - 1) * 100 * (1 if q > 0 else -1) if avg and m else None
        rows.append([s, (f"{q:+.6g}", ""), px(s, avg), px(s, m), (fmt(pl, "{:+,.2f}"), "up" if (pl or 0) >= 0 else "down"),
                     (fmt(chg, "{:+.2f}%"), "up" if (chg or 0) >= 0 else "down")])
    positions = rows_table(["Instrument", "Qty", "Avg.", "LTP", "P&L", "Chg."], rows, "tbl") if rows else \
        '<div style="padding:16px; color:#999">You have no open positions.</div>'
    status = {"FILLED": ("complete", "ok"), "PARTIAL": ("partial", "open"), "LIVE": ("open", "open"), "SENT": ("pending", "open"),
              "IOC MISS": ("cancelled", "can"), "IOC PART": ("partial", "open")}
    jr = []
    for j in reversed(eng(a).get("journal") or []):
        cid, s, side, qty, p_, tif, why, tx, _, _, _, res, avg, filled, slip, liq = j
        word, cl = status.get(res, ("rejected", "rej") if res.startswith("REJ") else ("cancelled", "can"))
        jr.append([(hms(tx, 0), "l"), (f'<span class="tag {"buy" if side == "B" else "sell"}">{"buy" if side == "B" else "sell"}</span>', "l"),
                   (e(s), "l"), e(f"{filled:.6g} / {qty:.6g}"), e("MKT" if p_ is None else px(s, p_)), e(px(s, avg) if avg else "-"),
                   (f'<span class="tag {cl}">{word}</span>', ""), (e("bot" if why != "manual (operator)" else "you"), "mut")])
    orders = rows_table(["Time", "Type", "Instrument", "Qty.", "Price", "Avg. price", "Status", "Placed by"], jr[:14],
                        "tbl", left=(0, 1, 2), raw=True) if jr else '<div style="padding:16px; color:#999">No orders today.</div>'
    st.html(f'<div class="web"><div class="card"><h4>Positions ({len(rows)})</h4>{positions}</div><div style="height:8px"></div>'
            f'<div class="card"><h4>Orders</h4>{orders}</div></div>')


@st.fragment
def web_ticket(name):
    a = agent(name) or {}
    st.html('<div class="web"><div class="card"><h4>Place order</h4></div></div>')
    side = st.radio("side", ["Buy", "Sell"], horizontal=True, key=f"{name}_side", label_visibility="collapsed")
    if side == "Sell":
        st.html('<style>[data-testid="stMain"] .stButton button[kind="primary"]{background:#ff5722 !important;'
                'border-color:#ff5722 !important}</style>')
    sym = st.selectbox("Instrument", SYMS, key=f"{name}_sym")
    typ = st.radio("type", ["Market", "Limit"], horizontal=True, key=f"{name}_typ", label_visibility="collapsed")
    notional = st.number_input("Amount (USD)", 1_000, 200_000, 10_000, 1_000, key=f"{name}_ntl")
    off = st.number_input("Limit: bp away from mid", -20.0, 50.0, 2.0, 0.5, key=f"{name}_off", disabled=typ == "Market")
    if st.button(f"{side} {sym[:-4]}", key=f"{name}_send", width="stretch", type="primary"):
        send(name, "order", s=sym, side=side[0], notional=notional, type="MKT" if typ == "Market" else "LMT", offset_bp=off)
    c1, c2 = st.columns(2)
    if c1.button("Cancel open", key=f"{name}_cxl", width="stretch"):
        send(name, "cancel_all")
    if c2.button("Exit all", key=f"{name}_flat", width="stretch"):
        send(name, "flatten")
    ctl = a.get("ctl") or {}
    st.html(f'<div class="web" style="margin-top:10px"><div class="card"><h4>Trading bot &middot; {e(a.get("strategy", ""))}'
            f'<span style="float:right" class="tag {"can" if ctl.get("paused") else "ok"}">'
            f'{"flattening" if ctl.get("flattening") else "off" if ctl.get("paused") else "running"}</span></h4></div></div>')
    c1, c2 = st.columns(2)
    if c1.button("Stop bot", key=f"{name}_pause", width="stretch"):
        send(name, "pause")
    if c2.button("Start bot", key=f"{name}_resume", width="stretch"):
        send(name, "resume")
    params_editor(name, ctl.get("params") or {}, "Save settings")


def params_editor(name, params, label):
    new = {}
    for k, (v, lo, hi, desc) in params.items():
        isint = isinstance(v, int) and isinstance(lo, int) and isinstance(hi, int)
        step = 1 if isint else round((hi - lo) / 100, 6)
        new[k] = st.number_input(k, lo if isint else float(lo), hi if isint else float(hi), v if isint else float(v),
                                 step, key=f"{name}_p_{k}", help=desc)
    if params and st.button(label, key=f"{name}_apply", width="stretch"):
        for k, v in new.items():
            if v != params[k][0]:
                send(name, "set", param=k, value=v)


def broker(name):
    skins.use("web")
    web_top(name)
    left, mid, right = st.columns([1.05, 2.6, 0.95])
    with left:
        web_left(name)
    with mid:
        web_center(name)
    with right:
        web_ticket(name)


# ============================================================================ institutional: EMS
@st.fragment(run_every=1.0)
def ems_live(name):
    a = agent(name)
    tel = C.latest_tel() or {}
    if not a:
        st.html('<div class="desk">' + desk_pane("Connection", "<p style='padding:8px'>Logging on to broker...</p>") + "</div>")
        return
    d = eng(a).get("detail") or {}
    view = a.get("view") or {}
    prow = []
    for p in d.get("parents") or []:
        done, n = p["slices"]
        pct = 100 * p["filled"] / p["qty"] if p["qty"] else 0
        barw = int(pct / 10)
        cls = "good" if p["status"] == "DONE" else "bk" if p["status"] == "WORKING" else "bad"
        sf = p["shortfall"]
        prow.append({"cells": [(p["id"], "num"), (p["status"], cls), ("Buy" if p["side"] == "B" else "Sell", "bid" if p["side"] == "B" else "ask"),
                               p["s"], (f"{p['qty']:.5f}", "num"), (f"{p['filled']:.5f}", "num"),
                               ("█" * barw + "░" * (10 - barw) + f" {pct:5.1f}%", "num l"), (f"{done}/{n}", "num"),
                               (px(p["s"], p["arrival"]), "num"), (px(p["s"], p["avg"]) if p["avg"] else "", "num"),
                               (fmt(sf, "{:+.2f}"), "num " + ("neg" if (sf or 0) > 0 else "pos")),
                               (datetime.fromtimestamp(p["t0"]).strftime("%H:%M:%S"), "num"), (f"{p['elapsed']:.0f}s", "num"),
                               "TWAP"], "cls": "sel" if p["status"] == "WORKING" else ""})
    parents = rows_table(["ID", "Status", "Side", "Symbol", "Qty", "Filled", "Progress", "Slices", "Arrival", "Avg Px",
                          "Slip bp", "Start", "Elapsed", "Algo"], prow, "grid", left=(1, 2, 3, 6, 13))
    crow = []
    for j in reversed(eng(a).get("journal") or []):
        cid, s, side, qty, p_, tif, why, tx, _, _, rtt, res, avg, filled, slip, liq = j
        crow.append([(hms(tx, 3), "num l"), cid, why, ("Buy" if side == "B" else "Sell", "bid" if side == "B" else "ask"), s,
                     (f"{qty:.6f}", "num"), ("MKT" if p_ is None else px(s, p_), "num"), (f"{filled:.6f}", "num"),
                     (px(s, avg) if avg else "", "num"), (fmt(slip, "{:+.2f}"), "num " + ("neg" if (slip or 0) > 0 else "pos")),
                     (fmt(rtt, "{:.1f}"), "num"), (res, "good" if res == "FILLED" else "bad" if res.startswith("REJ") else "")])
    children = rows_table(["Sent", "ClOrdID", "Parent / slice", "Side", "Symbol", "Qty", "Px", "Filled", "Avg Px",
                           "Slip vs mid bp", "Ack ms", "State"], crow[:16], "grid", left=(0, 1, 2, 3, 4, 11))
    mrow, pos = [], a.get("pos") or {}
    for s in SYMS:
        v = view.get(s)
        if not v:
            continue
        q = pos.get(s, 0)
        mrow.append([(s, "bold"), (px(s, v[0]), "num bid"), (px(s, v[1]), "num ask"), (f"{v[2]:.0f}", "num"),
                     (f"{q:+.6f}" if q else "0", "num"), (f"{q * (v[0] + v[1]) / 2:+,.0f}", "num"),
                     (px(s, (a.get("avg_px") or {}).get(s)), "num")])
    market = rows_table(["Symbol", "Bid", "Ask", "Age ms", "Position", "Value $"], [r[:6] for r in mrow], "grid")
    ctl = a.get("ctl") or {}
    st.html(f'<div class="desk">{desk_pane("Parent Orders", parents)}<div style="height:4px"></div>'
            f'<div style="display:flex; gap:4px"><div style="flex:2">{desk_pane("Child Orders (routed to MATCH01)", children, 330)}</div>'
            f'<div style="flex:1">{desk_pane("Market & Positions", market)}</div></div>'
            + status_bar([f"Logged on {name.upper()}" if a.get("connected") else "DISCONNECTED",
                          "Flattening" if ctl.get("flattening") else "Algo engine STOPPED" if ctl.get("paused") else "Algo engine RUNNING",
                          f"P&L {a['pnl']:+,.2f}", f"Fees {a['fees']:,.2f}", f"Orders {a['n_orders']:,}",
                          f"Fills {a['n_fills']:,}", f"Rejects {a['n_rejects']}", f"host {MACHINE.get(name)}",
                          f"pid {ctl.get('pid', '-')}", datetime.now().strftime("%H:%M:%S")]) + "</div>")


@st.fragment
def ems_controls(name):
    a = agent(name) or {}
    st.html('<div class="desk" style="background:#f0f0f0; border:1px solid #a8a8a8; padding:2px 8px"><b>Algo settings</b></div>')
    params_editor(name, (a.get("ctl") or {}).get("params") or {}, "Apply to next parent")
    st.html('<div class="desk" style="background:#f0f0f0; border:1px solid #a8a8a8; padding:2px 8px; margin-top:6px">'
            '<b>Manual order (DMA)</b></div>')
    sym = st.selectbox("Symbol", SYMS, key=f"{name}_sym")
    side = st.radio("Side", ["Buy", "Sell"], horizontal=True, key=f"{name}_side")
    notional = st.number_input("Value USD", 1_000, 200_000, 25_000, 1_000, key=f"{name}_ntl")
    if st.button("Send market order", key=f"{name}_send", width="stretch"):
        send(name, "order", s=sym, side=side[0], notional=notional, type="MKT")


@st.fragment
def ems_toolbar(name):
    b = st.columns([0.8, 0.8, 0.8, 0.9, 5])
    if b[0].button("Stop Algos", key=f"{name}_pause"):
        send(name, "pause")
    if b[1].button("Start Algos", key=f"{name}_resume"):
        send(name, "resume")
    if b[2].button("Cancel All", key=f"{name}_cxl"):
        send(name, "cancel_all")
    if b[3].button("Flatten Book", key=f"{name}_flat"):
        send(name, "flatten")


def ems(name):
    skins.use("desk")
    desk_chrome(f"FlowEMS 7  -  {name.upper()} [{MACHINE.get(name)}]  -  Execution Management",
                ["File", "Orders", "Algos", "Blotter", "Window", "Help"])
    ems_toolbar(name)
    main, side = st.columns([4.2, 1])
    with main:
        ems_live(name)
    with side:
        ems_controls(name)


# ============================================================================ HFT: engineering console
def qpane(title, body, right="", height=None):
    h = f' style="height:{height}px"' if height else ""
    return (f'<div class="qp"><div class="qh"><span>{e(title)}</span><i>{e(right)}</i></div>'
            f'<div class="qb"{h}>{body}</div></div>')


def qtable(cols, rows, left=(0,), raw=False):
    return rows_table(cols, rows, "qt", left=left, raw=raw)


def sgn(v, eps=0.0):
    return "g" if v is not None and v > eps else "r" if v is not None and v < -eps else ""


def latency_pane(a):
    E = eng(a)
    lat = E.get("lat") or {}
    rows = []
    for key, label, unit in (("feed_rx_us", "feed -> rx", "us"), ("decide_us", "rx -> tx (decide)", "us"),
                             ("t2t_us", "tick-to-trade", "us"), ("rtt_ms", "order rtt", "ms")):
        v = lat.get(key)
        if not v:
            rows.append([label, "-", "-", "-", "-", "-", "-", unit])
            continue
        n, p50, p90, p99, p999, mx = v
        f_ = "{:,.1f}" if unit == "us" else "{:,.3f}"
        rows.append([label, f"{n:,}", (f_.format(p50), "w"), f_.format(p90), (f_.format(p99), "a" if p99 > 4 * p50 else ""),
                     f_.format(p999), f_.format(mx), (unit, "d")])
    tbl = qtable(["stage", "n", "p50", "p90", "p99", "p99.9", "max", ""], rows)
    xl = a.get("lat") or {}
    rows2 = [[k.replace("_ms", ""), fmt(v[0], "{:.3f}"), fmt(v[1], "{:.3f}")] for k, v in xl.items()]
    tbl2 = qtable(["matcher view (ms)", "p50", "p99"], rows2)
    edges, counts = (E.get("hist") or [[], []])
    hist = ""
    if counts and sum(counts):
        top = max(counts)
        labels = [f"<{edges[0]}"] + [f"{edges[i]}-{edges[i + 1]}" for i in range(len(edges) - 1)] + [f">{edges[-1]}"]
        tot, cum = sum(counts), 0
        lines = []
        for lab, c in zip(labels, counts):
            cum += c
            if c == 0 and cum == 0:
                continue
            bar = "#" * int(round(28 * c / top))
            lines.append(f'{lab:>12} us {span(bar.ljust(28), "c")} {c:>6,} {span(f"{100 * cum / tot:6.2f}%", "d")}')
            if cum == tot:
                break
        hist = '<div class="qpre" style="margin-top:4px">' + span("     t2t bucket  distribution                   count    cum", "d") \
               + "\n" + "\n".join(lines) + "</div>"
    return qpane("latency", tbl + tbl2 + hist, "agent clock, last 4000 orders")


def flow_pane(a):
    E = eng(a)
    c = E.get("cnt") or {}
    r1, r10 = E.get("rate") or [0, 0]
    o, fl = c.get("orders", 0), c.get("fills", 0)
    rows = [("orders sent", f"{o:,}"), ("  rate 1s / 10s", f"{r1:,} / {r10:,.1f} per s"),
            ("exec reports", f"fill {fl:,}  ack {c.get('acks', 0):,}  cxld {c.get('cxld', 0):,}"),
            ("cancels sent", f"{c.get('cxl_sent', 0):,}"), ("rejects", (f"{c.get('rejects', 0):,}", "r" if c.get("rejects") else "")),
            ("ioc misses", f"{c.get('ioc_miss', 0):,}"), ("working now", f"{len(a.get('orders') or [])}"),
            ("order/trade ratio", f"{o / fl:.1f}" if fl else "-"), ("fill ratio", f"{fl / o:.1%}" if o else "-"),
            ("cancel ratio", f"{c.get('cxl_sent', 0) / o:.1%}" if o else "-"),
            ("md gaps", f"{(a.get('state') or {}).get('md_gaps', 0)}")]
    body = qtable(["", ""], [[k, v if isinstance(v, tuple) else (v, "w")] for k, v in rows])
    return qpane("order flow", body, "own counters")


def risk_pane(a, tel, ex):
    syms = tel["symbols"]
    pos = a.get("pos") or {}
    rows, net, gross, worst = [], 0.0, 0.0, 0.0
    for s in SYMS:
        q = pos.get(s, 0)
        v = q * (syms[s].get("mid") or 0)
        net += v
        gross += abs(v)
        worst = max(worst, abs(v))
        rows.append([s[:-4], (f"{q:+.5f}" if q else "0", sgn(q)), (f"{v:+,.0f}", sgn(v)),
                     px(s, (a.get("avg_px") or {}).get(s)) if q else "-"])
    lim = ex.get("max_pos") or config.MAX_POS_NOTIONAL
    vol = a.get("volume") or 0
    mo = a.get("markout_bps") or {}
    kv = [("pnl", f"{a['pnl']:+,.2f}", sgn(a["pnl"])), ("fees net", f"{a['fees']:+,.2f}", ""),
          ("net delta", f"{net:+,.0f}", sgn(net, 1)), ("gross", f"{gross:,.0f}", ""),
          ("limit use", f"{worst / lim:.0%}", "a" if worst / lim > .6 else ""),
          ("maker share", f"{a.get('maker_vol', 0) / vol:.0%}" if vol else "-", ""),
          ("markout 100ms/1s/5s", " / ".join(fmt(mo.get(h), "{:+.2f}") for h in ("100ms", "1s", "5s")), ""),
          ("kill switch", "ON" if a.get("killed") else "off", "r" if a.get("killed") else "d")]
    body = qtable(["sym", "pos", "usd", "avg"], rows) + qtable(["", ""], [[k, (v, c or "w")] for k, v, c in kv])
    return qpane("risk / p&l", body, "exchange record")


def view_pane(a):
    rows = []
    for s in SYMS:
        v = (a.get("view") or {}).get(s)
        if not v:
            continue
        rows.append([s[:-4], (px(s, v[0]), "c"), (px(s, v[1]), "r"), f"{v[3]:.3f}", (f"{v[2]:.0f}", "a" if v[2] > 500 else "")])
    return qpane("market data (as received)", qtable(["sym", "bid", "ask", "lat ms", "age ms"], rows), "feed direct")


# ---- strategy panes
def mm_pane(a, tel):
    d = eng(a).get("detail") or {}
    ours = {}
    for cid, s, side, p_, q_, stt in a.get("orders") or []:
        ours.setdefault((s, side, p_), 0.0)
        ours[(s, side, p_)] += q_
    blocks = []
    for s in SYMS:
        x = tel["symbols"][s]
        info = (d.get("syms") or {}).get(s) or {}
        lv = {}
        for p_, q_, n in x["book"]["asks"]:
            lv[("S", p_)] = [q_, n]
        for p_, q_, n in x["book"]["bids"]:
            lv[("B", p_)] = [q_, n]
        lv.setdefault(("S", x["ask"]), [0, 0])
        lv.setdefault(("B", x["bid"]), [0, 0])
        asks = sorted([p_ for sd, p_ in lv if sd == "S"])[:6][::-1]
        bids = sorted([p_ for sd, p_ in lv if sd == "B"], reverse=True)[:6]
        rows = []
        for p_ in asks:
            mine = ours.get((s, "S", p_), 0)
            other = max(0.0, lv[("S", p_)][0] - mine) + (x["asz"] if p_ == x["ask"] else 0)
            rows.append(["", "", (px(s, p_), "mka"), (f"{other:.4f}" if other else "", ""),
                         (f"{mine:.4f}" if mine else "", "oura" if mine else "")])
        fair = info.get("fair")
        rows.append({"cells": ["", "", (f"fair {px(s, fair)}" if fair else "-", "a"), "", ""], "cls": "mid"})
        for p_ in bids:
            mine = ours.get((s, "B", p_), 0)
            other = max(0.0, lv[("B", p_)][0] - mine) + (x["bsz"] if p_ == x["bid"] else 0)
            rows.append([(f"{mine:.4f}" if mine else "", "ourb" if mine else ""), (f"{other:.4f}" if other else "", ""),
                         (px(s, p_), "mkb"), "", ""])
        ladder = qtable(["our bid", "mkt bid", "price", "mkt ask", "our ask"], rows, left=())
        g = info.get("guard_ms") or 0
        inv = info.get("inv_usd") or 0
        guard = span(f"PULLED {g}ms", "a") if g else span("armed", "d")
        foot = (f'<div class="qpre">half {fmt(info.get("half_bp"), "{:.2f}")}bp  skew {fmt(info.get("skew_bp"), "{:+.2f}")}bp  '
                f'inv {span(f"{inv:+,}", sgn(inv))}\nrequotes {info.get("requotes", 0):,}  guard {guard}</div>')
        spread = fmt(x.get("spread_bps"), "{:.2f}")
        blocks.append(f'<div style="flex:1">{qpane(s, ladder + foot, f"spread {spread}bp")}</div>')
    head = (f'max inventory {d.get("max_inv", 0):,.0f} usd   requote threshold {d.get("requote_bps", 0)}bp   '
            f'quotes live {(a.get("state") or {}).get("live_quotes", 0)}   guard trips {(a.get("state") or {}).get("guard_trips", 0)}')
    return f'<div class="qbar" style="margin-bottom:4px">quote engine &nbsp; {e(head)}</div>' \
           f'<div style="display:flex; gap:4px">{"".join(blocks)}</div>'


def latarb_pane(a):
    d = eng(a).get("detail") or {}
    params = {k: v[0] for k, v in ((a.get("ctl") or {}).get("params") or {}).items()}
    trig = params.get("trigger_bps", 2.0)
    mv = d.get("btc_move_bps") or 0
    w = 41
    pos_ = int(max(0, min(w - 1, (mv / (2 * trig) + 0.5) * (w - 1))))
    lo, hi = int(0.25 * (w - 1)), int(0.75 * (w - 1))
    gauge = "".join("|" if i in (lo, hi) else "*" if i == pos_ else "-" for i in range(w))
    gauge = gauge[:pos_] + span("*", "a" if abs(mv) >= trig else "w") + gauge[pos_ + 1:]
    ago = d.get("last_trigger_ago_ms")
    head = (f'BTC move over {d.get("window_ms", 0)}ms {span(f"{mv:+7.2f}bp", sgn(mv, .05))}   '
            f'-{trig:g} [{gauge}] +{trig:g}   last trigger {fmt(ago / 1e3 if ago else None, "{:.1f}")}s ago   '
            f'hit rate {fmt(d.get("hit_rate"), "{:.0%}")}')
    rows = []
    for alt, x in (d.get("alts") or {}).items():
        edge = abs(x["exp_bps"]) - x["cost_bps"] - 0.5
        h = x.get("hold")
        if h:
            state = (f'{"LONG " if h["side"] == "B" else "SHORT"} {h["age_ms"]:>4}ms exp {h["exp_bps"]:+.1f} '
                     f'caught {h["caught"]:.0%}', "a")
        else:
            state = ("FLAT", "d")
        rows.append([alt, f'{x["beta"]:.2f}', f'{x["lag_ms"]}', (f'{x["exp_bps"]:+.2f}', sgn(x["exp_bps"], .05)),
                     f'{x["cost_bps"]:.2f}', (f"{edge:+.2f}", "g" if edge > 0 else "d"), state,
                     (fmt(x.get("last_cap"), "{:+.2f}"), sgn(x.get("last_cap")))])
    tbl = qtable(["alt", "beta", "cfg lag ms", "implied move bp", "cost bp", "edge bp", "position", "last capture bp"], rows,
                 left=(0, 6))
    caps = d.get("captures") or []
    blocks = "▁▂▃▄▅▆▇█"
    spark = ""
    if caps:
        mx = max(abs(c) for c in caps) or 1
        spark = "".join(span(blocks[min(7, int(abs(c) / mx * 7.99))], "g" if c > 0 else "r") for c in caps)
    body = (f'<div class="qpre">{head}</div>' + tbl +
            f'<div class="qpre" style="margin-top:4px">captures, last {len(caps)} trades (height = size, colour = sign)\n'
            f'<span style="font-size:20px; letter-spacing:1px">{spark}</span></div>')
    return qpane("lead-lag signal board", body, "implied = beta x BTC move; edge = |implied| - cost - 0.5bp")


def statarb_pane(a):
    d = eng(a).get("detail") or {}
    zi, zo = d.get("z_in", 2), d.get("z_out", 0.3)
    rows = []
    w, lim = 41, 4.0

    def col(z):
        return int(round((max(-lim, min(lim, z)) + lim) / (2 * lim) * (w - 1)))

    for alt, p in (d.get("pairs") or {}).items():
        z = p.get("z")
        g = ["-"] * w
        for t_ in (-zi, zi):
            g[col(t_)] = "|"
        for t_ in (-zo, zo):
            g[col(t_)] = ":"
        g[col(0)] = "+"
        gauge = "".join(g)
        if z is not None:
            c = col(z)
            gauge = gauge[:c] + "*" + gauge[c + 1:]
        legs = p.get("leg_alt") or 0
        state = ("SHORT SPREAD" if legs < 0 else "LONG SPREAD", "a") if legs else ("FLAT", "d")
        rows.append([f"{alt[:-4]}/BTC", fmt(p.get("beta"), "{:.3f}"), (fmt(z, "{:+.2f}"), "a" if z is not None and abs(z) >= zi else "w"),
                     (f"-4 {gauge} +4", "a" if z is not None and abs(z) >= zi else ""), fmt(p.get("sd_bp"), "{:.2f}"), (f"{legs:+.5f}" if legs else "0", sgn(legs)),
                     (f"{p.get('leg_btc') or 0:+.5f}" if legs else "0", sgn(p.get("leg_btc"))), state])
    tbl = qtable(["pair", "beta", "z", f"z gauge   | entry +-{zi:g}   : exit +-{zo:g}", "spread sd bp", "alt leg",
                  "btc leg", "state"], rows, left=(0, 3, 7), raw=False)
    obs, need = d.get("obs", 0), d.get("min_obs", 0)
    head = f'rolling OLS on log prices, window {d.get("window", 0)} samples @100ms, have {obs}' + \
        ("" if obs >= need else f"  (warming up, need {need})")
    return qpane("pairs board", f'<div class="qpre">{head}</div>' + tbl, "spread = log(alt) - beta log(BTC)")


def journal_pane(a):
    rows = []
    for j in reversed(eng(a).get("journal") or []):
        cid, s, side, qty, p_, tif, why, tx, frx, dec, rtt, res, avg, filled, slip, liq = j
        rc = "g" if res == "FILLED" else "r" if res.startswith("REJ") else "a" if res in ("PARTIAL", "IOC PART") else \
            "w" if res == "LIVE" else "d"
        rows.append([(hms(tx), "d"), cid, s[:-4], ("B" if side == "B" else "S", "c" if side == "B" else "r"), f"{qty:.5f}",
                     "MKT" if p_ is None else px(s, p_), tif or "", fmt(frx, "{:.1f}"), fmt(dec, "{:.1f}"),
                     fmt(rtt, "{:.3f}"), (res, rc), px(s, avg) if avg else "", (fmt(slip, "{:+.2f}"), sgn(-(slip or 0))),
                     liq or "", (why, "d")])
    tbl = qtable(["sent", "id", "sym", "s", "qty", "px", "tif", "feed>rx us", "decide us", "rtt ms", "state", "avg fill",
                  "slip bp", "liq", "why"], rows, left=(0, 2, 3, 6, 10, 14))
    return qpane("order journal", f'<div style="height:330px; overflow-y:auto">{tbl}</div>', "newest first, last 30")


def siglog_pane(a):
    lines = []
    for t, txt in reversed(eng(a).get("siglog") or []):
        cl = "a" if txt.startswith(("GUARD", "TRIGGER", "ENTRY")) else "g" if txt.startswith("EXIT") else \
            "c" if txt.startswith("operator") else ""
        lines.append(f'{span(hms(t), "d")} {span(txt, cl)}')
    return qpane("decision log", f'<div class="qlog" style="height:330px; white-space:pre-wrap">{chr(10).join(lines) or "-"}</div>',
                 "why the strategy acted")


@st.fragment(run_every=1.0)
def quant_live(name):
    a = agent(name)
    tel = C.latest_tel() or {}
    if not a or not tel.get("symbols"):
        st.html('<div class="qbar">connecting to order gateway ...</div>')
        return
    ex = tel.get("exchange") or {}
    ctl = a.get("ctl") or {}
    status = ("KILLED", "#ef5f5f") if a.get("killed") else ("DISCONNECTED", "#ef5f5f") if not a.get("connected") else \
        ("FLATTENING", "#e0b341") if ctl.get("flattening") else ("STOPPED", "#e0b341") if ctl.get("paused") else ("RUNNING", "#4cc27a")
    hb_age = (datetime.now().timestamp() - a["hb_t"] / 1e9) if a.get("hb_t") else None
    gw = (ex.get("gw_ms") or config.GATEWAY_LATENCY_MS)["hft"][0]
    st.html(f'<div class="qbar"><span><b>{e(name)}</b> &nbsp;{e(a.get("strategy", ""))} &nbsp; '
            f'<span class="st" style="background:{status[1]}">{status[0]}</span></span>'
            f'<span>host <b>{MACHINE.get(name)}</b> &nbsp; pid <b>{ctl.get("pid", "-")}</b> &nbsp; md <b>tcp :{config.FEED_PORT} direct</b>'
            f' &nbsp; oe <b>tcp :{config.ORDER_PORT}</b> gw <b>{gw:g}ms</b> &nbsp; hb <b>{fmt(hb_age, "{:.1f}")}s</b> &nbsp; '
            f'{datetime.now().strftime("%H:%M:%S")}</span></div>')
    st.html(f'<div class="q" style="display:flex; gap:4px"><div style="flex:1.45">{latency_pane(a)}</div>'
            f'<div style="flex:0.95">{flow_pane(a)}</div><div style="flex:1">{risk_pane(a, tel, ex)}</div>'
            f'<div style="flex:0.9">{view_pane(a)}</div></div>')
    strat = {"hft_mm": lambda: mm_pane(a, tel), "hft_latarb": lambda: latarb_pane(a), "hft_statarb": lambda: statarb_pane(a)}
    if name in strat:
        st.html(f'<div class="q">{strat[name]()}</div>')
    st.html(f'<div class="q" style="display:flex; gap:4px"><div style="flex:2.1">{journal_pane(a)}</div>'
            f'<div style="flex:1">{siglog_pane(a)}</div></div>')


@st.fragment
def quant_controls(name):
    a = agent(name) or {}
    st.html('<div class="qbar">params</div>')
    params_editor(name, (a.get("ctl") or {}).get("params") or {}, "apply params")
    st.html('<div class="qbar" style="margin-top:6px">manual order</div>')
    sym = st.selectbox("symbol", SYMS, key=f"{name}_sym")
    side = st.radio("side", ["BUY", "SELL"], horizontal=True, key=f"{name}_side", label_visibility="collapsed")
    notional = st.number_input("usd", 1_000, 200_000, 10_000, 1_000, key=f"{name}_ntl")
    if st.button(f"send {side} IOC", key=f"{name}_send", width="stretch"):
        send(name, "order", s=sym, side=side[0], notional=notional, type="MKT")


@st.fragment(run_every=1.0)
def quant_audit(name):
    lines = []
    for c in C.commands(name, 8) + [c for c in C.commands("exchange", 8) if c["args"].get("agent") == name]:
        ok = c["status"] == "applied"
        lines.append(f'{span(datetime.fromtimestamp(c["t"]).strftime("%H:%M:%S"), "d")} {e(c["cmd"])} '
                     f'{e(args_text(c["args"]))}\n  {span(("ok " + (c["reply"] or "")) if ok else c["status"] + " " + c["reply"], "g" if ok else "a")}')
    st.html(qpane("operator audit", f'<div class="qlog" style="height:200px; white-space:pre-wrap">{chr(10).join(lines) or "-"}</div>'))


@st.fragment
def quant_toolbar(name):
    b = st.columns([0.6, 0.6, 0.7, 0.8, 0.6, 0.7, 5])
    if b[0].button("start", key=f"{name}_resume"):
        send(name, "resume")
    if b[1].button("stop", key=f"{name}_pause"):
        send(name, "pause")
    if b[2].button("flatten", key=f"{name}_flat"):
        send(name, "flatten")
    if b[3].button("pull orders", key=f"{name}_cxl"):
        send(name, "cancel_all")
    if b[4].button("KILL", key=f"{name}_kill", type="primary"):
        send("exchange", "kill", agent=name)
    if b[5].button("release", key=f"{name}_unkill"):
        send("exchange", "unkill", agent=name)


def quant(name):
    skins.use("quant")
    quant_toolbar(name)
    main, side = st.columns([5.2, 1])
    with main:
        quant_live(name)
    with side:
        quant_controls(name)
        quant_audit(name)


def client(name):
    if name.startswith("hft"):
        quant(name)
    elif name == "inst_twap":
        ems(name)
    else:
        broker(name)
