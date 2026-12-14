"""Participant screens, laid out like the software each kind of participant really uses.

  retail / institutional (remote)  -> BROKER APP: watchlist, chart, positions, working orders, order
                                      history, order ticket. Prices are what the client itself has
                                      received through the relay (delayed), not the exchange's.
  HFT (colocated)                  -> STRATEGY MONITOR: strategy internals, per-symbol state, risk,
                                      latency percentiles, exec log; operator can stop / flatten /
                                      retune / kill.

Everything on the left is the participant's own data (its heartbeat: the quotes it has, the orders it
thinks are working, the exec reports it got) plus the exchange's record of it (P&L, positions, fills).
"""
import pandas as pd
import plotly.graph_objects as go
import streamlit as st

import analytics as an
import collector
import ui
from hftsim import config
from ui import NODE_COL, AGENT_COL, panel, header, table, fmt, chart, px, ts, who, titlebar, kv, log
from views_nodes import send, log_live, HOST, MACHINE

C = collector.shared()
SYMS = list(config.SYMBOLS)
REPORT = {"FILL": ("FILLED", "up"), "ACK": ("ACCEPTED", "w"), "CXLD": ("CANCELLED", "dim"), "REJ": ("REJECTED", "dn")}


def agent(name):
    return ((C.latest_tel() or {}).get("agents") or {}).get(name)


def status_of(a):
    ctl = a.get("ctl") or {}
    if a.get("killed"):
        return ("KILLED BY EXCHANGE", "off")
    if not a.get("connected"):
        return ("OFFLINE", "off")
    return ("AUTO-TRADING OFF", "warn") if ctl.get("paused") else ("ONLINE", "on")


def order_rows(a):
    return [[(c.split("-")[-1], "dim"), (s, "amb"), ui.side_cell(sd), "MKT" if p_ is None else px(s, p_), f"{q_:.6g}",
             (stt.upper(), "ye" if stt == "pending" else "dim" if stt == "cancelling" else "up")]
            for c, s, sd, p_, q_, stt in (a.get("orders") or [])]


def report_lines(a, n=15):
    lines = []
    for r in reversed(a.get("reports") or []):
        word, cl = REPORT.get(r.get("t"), (r.get("t"), ""))
        if r.get("t") == "FILL" and (r.get("leaves") or 0) > 1e-12:
            word, cl = "PART FILL", "ye"
        detail = ""
        if r.get("t") == "FILL":
            detail = f"{r['qty']:.6g} {r['s']} @ {px(r['s'], r['px'])} ({'maker' if r.get('liq') == 'M' else 'taker'})"
        elif r.get("t") == "REJ":
            detail = r.get("reason", "")
        elif r.get("leaves") is not None:
            detail = f"leaves {r['leaves']:.6g}"
        side = r.get("side")
        lines.append([(ts(r["rx"]), 14, "dim"), (word, 10, cl), (f"#{r.get('cid', '').split('-')[-1]}", 7, "dim"),
                      (("BUY" if side == "B" else "SELL") if side else "", 5, "up" if side == "B" else "dn"),
                      (detail, 0, "")])
    return lines[:n]


def position_rows(a, marks):
    rows = []
    for s, q in (a.get("pos") or {}).items():
        avg = (a.get("avg_px") or {}).get(s)
        mark = marks.get(s)
        upl = (mark - avg) * q if avg and mark else None
        rows.append([(s, "amb"), (f"{q:+.6g}", ui.cls_sign(q)), px(s, avg), px(s, mark),
                     f"{abs(q) * (mark or 0):,.0f}", (fmt(upl, "{:+,.2f}"), ui.cls_sign(upl))])
    return rows


# ======================================================================== retail: broker app
@st.fragment(run_every=1.0)
def broker_live(name):
    a = agent(name)
    col = AGENT_COL.get(name, NODE_COL["retail"])
    if not a:
        titlebar("BROKER APP", name, col, ("NOT CONNECTED", "off"), [])
        return panel("NO SESSION", f'<span class="dim">{name} has not logged in yet</span>', color=col)
    ctl = a.get("ctl") or {}
    view = a.get("view") or {}
    titlebar("BROKER APP", f"ACCOUNT {name.upper()}", col, status_of(a),
             [("host", MACHINE.get(name, "?")), ("ip", HOST), ("pid", ctl.get("pid", "-")),
              ("prices", "via relay :5556"), ("orders", f"→ :{config.ORDER_PORT}")])
    marks = {s: (v[0] + v[1]) / 2 for s, v in view.items()}
    opens = C.session_opens()

    c1, c2 = st.columns([1, 1.6])
    with c1:
        rows = []
        for s in SYMS:
            v = view.get(s)
            if not v:
                rows.append([(s, "amb"), "-", "-", "-", "-"])
                continue
            chg = (marks[s] / opens.get(s, marks[s]) - 1) * 100
            rows.append([(s, "amb"), (px(s, v[0]), "up"), (px(s, v[1]), "dn"),
                         (f"{chg:+.2f}%", ui.cls_sign(chg, .001)), f"{v[2]:.0f}"])
        panel("WATCHLIST", table(["SYMBOL", "BID", "ASK", "CHG", "AGE ms"], rows), "prices as received", color=col)
        exposure = sum(abs(q) * marks.get(s, 0) for s, q in (a.get("pos") or {}).items())
        panel("ACCOUNT", kv([
            ("account", f"{name} · {a.get('strategy')}"),
            ("P&L today", f"{a['pnl']:+,.2f} USD", ui.cls_sign(a["pnl"])),
            ("commissions", f"{a['fees']:,.2f} USD"),
            ("gross exposure", f"{exposure:,.0f} USD"),
            ("orders / fills", f"{a['n_orders']:,} / {a['n_fills']:,}"),
            ("rejected", a["n_rejects"], "dn" if a["n_rejects"] else ""),
            ("auto-trader", "OFF" if ctl.get("paused") else "ON", "ye" if ctl.get("paused") else "up")]), color=col)
    with c2:
        sym = st.radio("chart", SYMS, horizontal=True, key=f"{name}_chart", format_func=lambda s: s[:-4])
        cd = an.candles(C.quotes_df(sym))
        fig = go.Figure(go.Candlestick(x=cd.index, open=cd.open, high=cd.high, low=cd.low, close=cd.close,
                                       increasing_line_color=ui.UP, decreasing_line_color=ui.DN,
                                       increasing_fillcolor=ui.UP, decreasing_fillcolor=ui.DN, name=sym))
        fig.update_layout(xaxis_rangeslider_visible=False)
        chart(fig, f"{name}_cd", 292, legend=False)

    c1, c2 = st.columns([1, 1.15])
    with c1:
        rows = position_rows(a, marks)
        panel("POSITIONS", table(["SYMBOL", "QTY", "AVG PX", "LAST", "VALUE", "UNRL P&L"], rows) if rows else
              '<span class="dim">no open positions</span>', color=col)
        rows = order_rows(a)
        panel("WORKING ORDERS", table(["#", "SYMBOL", "SIDE", "PRICE", "QTY", "STATUS"], rows) if rows else
              '<span class="dim">no working orders</span>', color=col)
    with c2:
        panel("ORDER HISTORY", log(report_lines(a), 300), "confirmations from the exchange", color=col)


# ======================================================================== HFT: strategy monitor
@st.fragment(run_every=1.0)
def strategy_live(name):
    a = agent(name)
    col = AGENT_COL.get(name, NODE_COL["hft"])
    tel = C.latest_tel() or {}
    if not a:
        titlebar("STRATEGY MONITOR", name, col, ("NOT CONNECTED", "off"), [])
        return panel("NO SESSION", f'<span class="dim">{name} has not logged in yet</span>', color=col)
    ctl = a.get("ctl") or {}
    ex = tel.get("exchange") or {}
    stt = status_of(a)
    stt = ("STOPPED", "warn") if stt[0] == "AUTO-TRADING OFF" else ("RUNNING", "on") if stt[0] == "ONLINE" else stt
    titlebar("STRATEGY MONITOR", f"{name.upper()} · {a.get('strategy', '').upper()}", col, stt,
             [("host", MACHINE.get(name, "?")), ("ip", HOST), ("pid", ctl.get("pid", "-")),
              ("md", f"feed :{config.FEED_PORT} direct"),
              ("gw", f"{(ex.get('gw_ms') or config.GATEWAY_LATENCY_MS)['hft'][0]:g} ms")])
    view = a.get("view") or {}
    syms = tel["symbols"]
    marks = {s: (v[0] + v[1]) / 2 for s, v in view.items()}
    lat = a.get("lat") or {}
    mo = a.get("markout_bps") or {}
    vol = a.get("volume") or 0

    c1, c2, c3, c4 = st.columns(4)
    with c1:
        params = {k: v[0] for k, v in (ctl.get("params") or {}).items()}
        panel("PARAMETERS", kv([(k, f"{v:g}") for k, v in params.items()]), "live values", color=col)
    with c2:
        st_rows = [(k, "-" if v is None else (f"{v:g}" if isinstance(v, (int, float)) else v))
                   for k, v in (a.get("state") or {}).items()]
        panel("STRATEGY STATE", kv(st_rows), "heartbeat 500 ms", color=col)
    with c3:
        worst = max([abs(q) * syms[s]["mid"] for s, q in (a.get("pos") or {}).items()] + [0])
        net = sum(q * syms[s]["mid"] for s, q in (a.get("pos") or {}).items())
        panel("RISK", kv([
            ("P&L", f"{a['pnl']:+,.2f}", ui.cls_sign(a["pnl"])),
            ("fees (net rebates)", f"{a['fees']:+,.2f}"),
            ("net delta", f"{net:+,.0f} USD", ui.cls_sign(net, 1)),
            ("gross", f"{a['gross']:,.0f} USD"),
            ("limit use", f"{worst / (ex.get('max_pos') or config.MAX_POS_NOTIONAL):.0%}"),
            ("rejects", a["n_rejects"], "dn" if a["n_rejects"] else ""),
            ("kill switch", "ON" if a.get("killed") else "off", "dn" if a.get("killed") else "")]), color=col)
    with c4:
        rows = [[k[:-3], fmt(v[0], "{:.3f}"), fmt(v[1], "{:.3f}")] for k, v in lat.items()]
        panel("LATENCY ms", table(["PATH", "p50", "p99"], rows) + kv([
            ("orders / cancels", f"{a['n_orders']:,} / {a['n_cancels']:,}"),
            ("fills / maker share", f"{a['n_fills']:,} / {a.get('maker_vol', 0) / vol:.0%}" if vol else f"{a['n_fills']:,} / -"),
            ("markout 100ms/1s/5s", " / ".join(fmt(mo.get(h), "{:+.2f}") for h in ("100ms", "1s", "5s")))]),
            "t2t = feed event → order at matcher", color=col)

    work = {}
    for c, s, sd, p_, q_, stt_ in (a.get("orders") or []):
        work.setdefault((s, sd), []).append(p_)
    rows = []
    for s in SYMS:
        v = view.get(s)
        q = (a.get("pos") or {}).get(s, 0)
        bids, asks = work.get((s, "B"), []), work.get((s, "S"), [])
        rows.append([(s, "amb"), (f"{q:+.6g}" if q else "0", ui.cls_sign(q)), f"{q * syms[s]['mid']:+,.0f}",
                     px(s, (a.get("avg_px") or {}).get(s)), (px(s, v[0]) if v else "-", "up"),
                     (px(s, v[1]) if v else "-", "dn"), fmt(v and v[3], "{:.3f}"), fmt(v and v[2], "{:.0f}"),
                     (f"{len(bids)} @ {px(s, max(p for p in bids if p))}" if any(bids) else "-", "up" if bids else "dim"),
                     (f"{len(asks)} @ {px(s, min(p for p in asks if p))}" if any(asks) else "-", "dn" if asks else "dim")])
    panel("INSTRUMENTS", table(["SYMBOL", "POSITION", "USD", "AVG PX", "MKT BID", "MKT ASK", "MD LAT ms", "AGE ms",
                                "WORKING BID", "WORKING ASK"], rows), "market as this process sees it", color=col)

    c1, c2 = st.columns([1.3, 1])
    with c1:
        panel("EXEC LOG", log(report_lines(a, 15), 300), "reports received", color=col)
    with c2:
        f = C.fills_df()
        lines = []
        if len(f):
            f = f[(f["agg"] == name) | (f["pas"] == name)].tail(15).iloc[::-1]
            for r in f.itertuples():
                aggr = r.agg == name
                side = r.agg_side if aggr else ("S" if r.agg_side == "B" else "B")
                lines.append([(ts(r.t), 14, "dim"), ("BUY" if side == "B" else "SELL", 5, "up" if side == "B" else "dn"),
                              (r.s, 9, "amb"), (px(r.s, r.px), 11, "w"), (f"${r.notional:,.0f}", 9, ""),
                              ("TAKE" if aggr else "MAKE", 5, "dim"), (f"vs {r.pas if aggr else r.agg}", 0, "dim")])
        panel("TRADE BLOTTER", log(lines, 300), "exchange record", color=col)


# ======================================================================== controls
@st.fragment
def client_controls(name):
    a = agent(name) or {}
    hft = name.startswith("hft")
    col = AGENT_COL.get(name, NODE_COL["system"])
    header("ORDER TICKET" if not hft else "OPERATOR", "", col)
    if not hft:
        sym = st.selectbox("Symbol", SYMS, key=f"{name}_sym")
        side = st.radio("Side", ["BUY", "SELL"], horizontal=True, key=f"{name}_side")
        notional = st.number_input("Amount USD", 1_000, 200_000, 10_000, 1_000, key=f"{name}_ntl")
        typ = st.radio("Order type", ["MKT", "LMT"], horizontal=True, key=f"{name}_typ")
        off = st.number_input("Limit: bp from mid (+ below for buys)", -20.0, 50.0, 2.0, 0.5, key=f"{name}_off",
                              disabled=typ == "MKT")
        if st.button(f"Place {side} order", key=f"{name}_send", width="stretch", type="primary"):
            send(name, "order", f"{side} {sym} {typ}", s=sym, side=side[0], notional=notional, type=typ, offset_bp=off)
        c1, c2 = st.columns(2)
        if c1.button("Cancel all", key=f"{name}_cxl", width="stretch"):
            send(name, "cancel_all")
        if c2.button("Close all", key=f"{name}_flat", width="stretch", help="cancel all and close every position"):
            send(name, "flatten")
        st.markdown('<div class="navh" style="margin-left:0">Auto-trader</div>', unsafe_allow_html=True)
        c1, c2 = st.columns(2)
        if c1.button("Turn off", key=f"{name}_pause", width="stretch"):
            send(name, "pause")
        if c2.button("Turn on", key=f"{name}_resume", width="stretch"):
            send(name, "resume")
    else:
        c1, c2 = st.columns(2)
        if c1.button("Stop", key=f"{name}_pause", width="stretch"):
            send(name, "pause")
        if c2.button("Start", key=f"{name}_resume", width="stretch"):
            send(name, "resume")
        c1, c2 = st.columns(2)
        if c1.button("Flatten", key=f"{name}_flat", width="stretch", help="cancel all and close every position"):
            send(name, "flatten")
        if c2.button("Pull quotes", key=f"{name}_cxl", width="stretch"):
            send(name, "cancel_all")

    params = (a.get("ctl") or {}).get("params") or {}
    if params:
        st.markdown(f'<div class="navh" style="margin-left:0">{"Auto-trader settings" if not hft else "Parameters"}</div>',
                    unsafe_allow_html=True)
        new = {}
        for k, (v, lo, hi, label) in params.items():
            isint = isinstance(v, int) and isinstance(lo, int) and isinstance(hi, int)
            step = 1 if isint else (hi - lo) / 100
            new[k] = st.slider(k, lo if isint else float(lo), hi if isint else float(hi), v if isint else float(v), step,
                               key=f"{name}_p_{k}", help=label)
        if st.button("Apply", key=f"{name}_apply", width="stretch"):
            for k, v in new.items():
                if v != params[k][0]:
                    send(name, "set", f"{k}={v:g}", param=k, value=v)

    if hft:
        st.markdown('<div class="navh" style="margin-left:0">Manual hedge</div>', unsafe_allow_html=True)
        sym = st.selectbox("Symbol", SYMS, key=f"{name}_sym")
        side = st.radio("Side", ["BUY", "SELL"], horizontal=True, key=f"{name}_side")
        notional = st.number_input("USD", 1_000, 200_000, 10_000, 1_000, key=f"{name}_ntl")
        if st.button(f"Send {side} IOC", key=f"{name}_send", width="stretch", type="primary"):
            send(name, "order", f"{side} {sym} MKT", s=sym, side=side[0], notional=notional, type="MKT")
        st.markdown('<div class="navh" style="margin-left:0">Exchange kill switch</div>', unsafe_allow_html=True)
        c1, c2 = st.columns(2)
        if c1.button("Kill", key=f"{name}_kill", width="stretch"):
            send("exchange", "kill", f"kill {name}", agent=name)
        if c2.button("Release", key=f"{name}_unkill", width="stretch"):
            send("exchange", "unkill", f"release {name}", agent=name)


def client(name):
    left, right = st.columns([4, 1.15])
    with right:
        client_controls(name)
        log_live(name, AGENT_COL.get(name, NODE_COL["system"]))
    with left:
        if name.startswith("hft"):
            strategy_live(name)
        else:
            broker_live(name)
