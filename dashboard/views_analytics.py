"""Analysis screens: whole-market views that combine every node's data.

  market        quotes, bars + prints, depth ladder, lead-lag signal monitor, tape, alerts
  participants  blotter with P&L attribution (edge / fees / market), positions, curves
  cost          transaction cost & toxicity: markouts, who-trades-with-whom, internalisation
  infra         topology with live latencies, link stats, latency distributions
"""
from datetime import datetime

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import streamlit as st

import analytics as an
import collector
import ui
from hftsim import config
from ui import AGENT_COL, panel, header, table, notes, fmt, chart, px, ts, who

C = collector.shared()
SYMS, LEAD = list(config.SYMBOLS), config.LEADER
FEE_RT = 2 * config.TAKER_FEE_BPS     # round-trip taker fees, bps


@st.cache_data(ttl=5, show_spinner=False)
def lead_lag(alt):
    """Lead-lag is the most expensive calc: refresh it every 5 s, not every second."""
    return an.lead_lag(C.quotes_df(LEAD), C.quotes_df(alt))


def html_lines(text):
    """Plain text -> HTML that keeps its exact layout (monospace font assumed)."""
    return "<br>".join(l.replace(" ", "&nbsp;") for l in text.strip("\n").split("\n"))


def agents(tel):
    return (tel or {}).get("agents") or {}


# ======================================================================== market
def market(tel):
    sym = st.radio("instrument", SYMS, horizontal=True, key="sym")
    syms = tel["symbols"]
    q = {s: C.quotes_df(s) for s in SYMS}
    fills = C.fills_df()
    opens = C.session_opens()
    c1, c2, c3 = st.columns([5, 3, 3.3])

    with c1:
        rows = []
        for s in SYMS:
            x = syms[s]
            m1 = an.move_bps(q[s], 60_000)
            ses = (x["mid"] / opens.get(s, x["mid"]) - 1) * 1e4 if x.get("mid") else None
            b = x["book"]
            f = fills[fills.s == s] if len(fills) else fills
            rows.append([(s, "amb b" if s == sym else "amb"), (px(s, x["bid"]), "up"), (px(s, x["ask"]), "dn"),
                         px(s, x.get("last")), (fmt(m1, "{:+.1f}"), ui.cls_sign(m1, .05)),
                         (fmt(ses, "{:+.1f}"), ui.cls_sign(ses, .05)), fmt(x.get("spread_bps"), "{:.2f}"),
                         (px(s, b["bids"][0][0]) if b["bids"] else "-", "cy"),
                         (px(s, b["asks"][0][0]) if b["asks"] else "-", "cy"),
                         fmt(f.notional.sum() / 1e6 if len(f) else 0, "{:.2f}M"), len(f)])
        panel("QUOTE MONITOR", table(["INSTR", "BID", "ASK", "LAST", "Δ1M bp", "ΔSESS bp", "SPRD bp",
                                      "INT BID", "INT ASK", "VOL", "PRINTS"], rows), "ext = feed  int = our book")

        header(f"{sym}  2s BARS + EXCHANGE PRINTS", "▲ buy-initiated  ▼ sell-initiated  colour = aggressor")
        cd = an.candles(q[sym])
        fig = go.Figure(go.Candlestick(x=cd.index, open=cd.open, high=cd.high, low=cd.low, close=cd.close,
                                       increasing_line_color=ui.UP, decreasing_line_color=ui.DN, name=sym,
                                       increasing_fillcolor=ui.UP, decreasing_fillcolor=ui.DN))
        if len(fills) and len(cd):
            f = fills[(fills.s == sym) & (pd.to_datetime(fills.t, unit="ns") >= cd.index[0])]
            for side, mk in (("B", "triangle-up"), ("S", "triangle-down")):
                g = f[f.agg_side == side]
                fig.add_scatter(x=pd.to_datetime(g.t, unit="ns"), y=g.px, mode="markers", name=f"{side} prints",
                                marker=dict(symbol=mk, size=np.clip(np.sqrt(g.notional) / 25, 5, 16),
                                            color=[AGENT_COL.get(a, "#777") for a in g["agg"]],
                                            line=dict(width=0)),
                                text=g["agg"] + " → " + g.pas, hovertemplate="%{text}<br>%{y}<extra></extra>")
        fig.update_layout(xaxis_rangeslider_visible=False)
        chart(fig, "bars", 300, legend=False)

        rows, sig_notes = [], []
        for alt in an.ALTS:
            ll = lead_lag(alt)
            z = (agents(tel).get("hft_statarb", {}).get("state") or {}).get(f"z_{alt[:3]}")
            if not ll:
                rows.append([(alt, "amb")] + ["-"] * 8 + [fmt(z, "{:+.2f}")])
                continue
            lag, rho, beta = ll[:3]
            bm, am = an.move_bps(q[LEAD], lag), an.move_bps(q[alt], lag)
            gap = beta * bm - am                      # where the alt "should" be vs where it is
            cost = (syms[alt].get("spread_bps") or 0) + FEE_RT
            sig = ("BUY " + alt[:3], "up b") if gap > cost else ("SELL " + alt[:3], "dn b") if gap < -cost else ("—", "dim")
            rows.append([(alt, "amb"), f"{lag}", f"{rho:.2f}", f"{beta:.2f}", (f"{bm:+.2f}", ui.cls_sign(bm, .05)),
                         (f"{am:+.2f}", ui.cls_sign(am, .05)), (f"{gap:+.2f}", "w b"), f"{cost:.2f}", sig,
                         (fmt(z, "{:+.2f}"), "up" if z and z < -2 else "dn" if z and z > 2 else "")])
            sig_notes.append((rho, alt, lag, beta))
        panel("SIGNAL MONITOR  ·  BTC LEAD-LAG + PAIRS",
              table(["ALT", "LAG ms", "ρ", "β", "BTC Δ bp", "ALT Δ bp", "GAP bp", "COST bp", "LAT-ARB", "PAIR z"],
                    rows),
              "gap = β·BTCΔ − altΔ over the lag; trade if |gap| > spread + 2 fees")

    with c2:
        x = syms[sym]
        lv = [("S", p_, q_, f"INT×{n}") for p_, q_, n in x["book"]["asks"]] + [("S", x["ask"], x["asz"], "EXT")]
        lv += [("B", p_, q_, f"INT×{n}") for p_, q_, n in x["book"]["bids"]] + [("B", x["bid"], x["bsz"], "EXT")]
        asks = sorted([l for l in lv if l[0] == "S"], key=lambda l: l[1])[:6][::-1]
        bids = sorted([l for l in lv if l[0] == "B"], key=lambda l: -l[1])[:6]
        mx = max([l[1] * l[2] for l in asks + bids] + [1])
        rows = []
        for l in asks + [None] + bids:
            if l is None:
                rows.append([("", ""), (f"MID {px(sym, x['mid'])}", "amb b"), (f"{x.get('spread_bps') or 0:.2f}bp", "amb"), ""])
                continue
            side, p_, q_, src = l
            w = 100 * p_ * q_ / mx
            rgb = "255,59,59" if side == "S" else "0,210,106"
            bar = f"background:linear-gradient(to left, rgba({rgb},.28) {w:.0f}%, transparent {w:.0f}%)"
            rows.append([(src, "cy" if src != "EXT" else "dim"), (px(sym, p_), "dn" if side == "S" else "up"),
                         (f"{q_:,.4f}", "", bar), f"{p_ * q_ / 1e3:,.0f}k"])
        panel(f"DEPTH  {sym}", table(["SRC", "PRICE", "SIZE", "USD"], rows), "EXT=outside mkt  INT=our book")

        rows = []
        for s in SYMS:
            micro, dev, imb = an.microprice(syms[s])
            rows.append([(s[:-4], "amb"), (f"{imb:+.2f}", ui.cls_sign(imb, .1)), (f"{dev:+.2f}", ui.cls_sign(dev, .05)),
                         ("bid heavy ↑" if imb > .3 else "ask heavy ↓" if imb < -.3 else "balanced",
                          ui.cls_sign(imb, .3))])
        panel("BOOK PRESSURE", table(["INSTR", "IMBAL", "μPX−MID bp", "READ"], rows), "microprice leads mid")

        best = max(sig_notes, default=None)
        inter = syms[sym]["book"]
        n = [f'BTC leads <b class="amb">{best[1][:3]}</b> by <b class="w">{best[2]} ms</b> (ρ {best[0]:.2f}); a 4 bp BTC jump'
             f' implies <b class="w">{best[3] * 4:+.1f} bp</b> in {best[1][:3]} before its quote moves.' if best else
             "Lead-lag needs ~10 s of data.",
             (f'Our book on {sym[:3]}: {len(inter["bids"])}×bid / {len(inter["asks"])}×ask levels; best internal '
              f'is inside the outside spread → aggressive flow trades with the market maker, not the street.'
              if inter["bids"] and inter["asks"] else f"No internal quotes on {sym[:3]} right now (MM paused or flat)."),
             f'Retail sees this screen ~{an.pctl(C.latency()["relay"], 50) or 0:.0f} ms late; HFT ~'
             f'{an.pctl(C.latency()["colo"], 50) or 0:.1f} ms.']
        panel("ANALYST NOTES", notes(n))

    with c3:
        rows = []
        if len(fills):
            for r in fills.tail(24).iloc[::-1].itertuples():
                cl = "up" if r.agg_side == "B" else "dn"
                rows.append([ts(r.t), (r.s[:-4], "amb"), ("BUY" if r.agg_side == "B" else "SELL", cl),
                             (px(r.s, r.px), cl), f"{r.notional / 1e3:,.1f}k", who(r.agg), who(r.pas)])
        panel("TIME & SALES  ·  OUR EXCHANGE", table(["TIME", "SYM", "SIDE", "PRICE", "USD", "AGGRESSOR", "PASSIVE"],
                                                     rows, left=(0, 5, 6)), f"{len(fills):,} prints")
        lvl = {"alert": "dn b", "warn": "amb", "good": "up", "info": "w"}
        rows = [[datetime.fromtimestamp(t).strftime("%H:%M:%S"), (txt, lvl.get(l, ""))] for t, l, txt in C.events_list(16)]
        panel("ALERTS", table(["TIME", "EVENT"], rows, left=(0, 1)), "live")


# ======================================================================== participants
def participants(tel):
    ags = agents(tel)
    syms = tel["symbols"]
    order = sorted(ags, key=lambda n: -(ags[n].get("pnl") or 0))
    rows, att = [], {}
    for n in order:
        a = ags[n]
        at = att[n] = an.attribution(a)
        vol = a.get("volume") or 0
        net = sum(q * syms[s]["mid"] for s, q in (a.get("pos") or {}).items())
        mo1 = (a.get("markout_bps") or {}).get("1s")
        t2t = (a.get("lat") or {}).get("t2t_ms", [None])[0]
        rows.append([who(n), (a["kind"].upper(), "cy" if a["kind"] == "hft" else "ye"), (a.get("strategy", ""), "dim"),
                     (fmt(a.get("pnl"), "{:+,.0f}"), ui.cls_sign(a.get("pnl")) + " b"),
                     (fmt(at["edge"], "{:+,.0f}"), ui.cls_sign(at["edge"])), (fmt(at["fees"], "{:+,.0f}"), ui.cls_sign(at["fees"])),
                     (fmt(at["market"], "{:+,.0f}"), ui.cls_sign(at["market"])), f"{vol / 1e6:,.2f}M",
                     fmt(a["pnl"] / vol * 1e6 if vol else None, "{:+,.0f}"), a.get("n_fills"), a.get("n_orders"),
                     fmt(a.get("n_cancels", 0) / max(1, a.get("n_fills", 0)), "{:,.1f}"),
                     fmt(a.get("maker_vol", 0) / vol * 100 if vol else None, "{:.0f}%"),
                     f"{(a.get('gross') or 0) / 1e3:,.0f}k", (f"{net / 1e3:+,.0f}k", ui.cls_sign(net, 1)),
                     (fmt(mo1, "{:+.2f}"), ui.cls_sign(mo1, .1)), fmt(t2t, "{:.2f}")])
    panel("PARTICIPANT BLOTTER  ·  P&L ATTRIBUTION",
          table(["PARTICIPANT", "TIER", "STRATEGY", "P&L $", "EDGE $", "FEES $", "MARKET $", "VOLUME", "$/1M",
                 "FILLS", "ORDERS", "CXL/FILL", "MAKER", "GROSS", "NET POS", "MKO 1s", "T2T ms"], rows, left=(0, 1, 2)),
          "EDGE = 5s markout × vol (skill)   MARKET = inventory × price moves (luck)")

    c1, c2 = st.columns([3, 2])
    with c1:
        header("P&L CURVES", "USD, marked to feed mid")
        h = C.tel_history()[-1200:]
        fig = go.Figure()
        for n in order:
            ys = [(pd.to_datetime(s["t"], unit="ns"), s["agents"][n]["pnl"]) for s in h if n in s.get("agents", {})]
            if ys:
                t_, v_ = zip(*ys)
                fig.add_scatter(x=t_, y=v_, name=n, mode="lines", line=dict(color=AGENT_COL.get(n), width=1.6,
                                dash="solid" if ags[n]["kind"] == "hft" else "dot"))
        chart(fig, "pnl_curves", 300)
    with c2:
        header("WHERE THE P&L CAME FROM", "edge vs fees vs market")
        fig = go.Figure()
        for k, col in (("edge", "#29b6f6"), ("fees", "#ff5252"), ("market", "#777")):
            fig.add_bar(y=order, x=[att[n][k] for n in order], name=k, orientation="h", marker_color=col)
        fig.update_layout(barmode="relative", hovermode="y unified")
        fig.update_yaxes(side="left", autorange="reversed")
        chart(fig, "attrib", 300)

    c1, c2 = st.columns([3, 2])
    with c1:
        rows = []
        for n in order:
            pos = ags[n].get("pos") or {}
            rows.append([who(n)] + [(f"{pos.get(s, 0) * syms[s]['mid'] / 1e3:+,.1f}k" if abs(pos.get(s, 0)) > 1e-9 else "·",
                                     ui.cls_sign(pos.get(s, 0), 1e-9)) for s in SYMS])
        panel("POSITIONS  (USD notional)", table(["PARTICIPANT"] + SYMS, rows))
    with c2:
        k = {kind: [n for n in ags if ags[n]["kind"] == kind] for kind in ("hft", "retail")}
        tot = {kind: {f: sum(att[n][f] for n in k[kind]) for f in ("edge", "fees", "market")} for kind in k}
        pn = {kind: sum(ags[n]["pnl"] for n in k[kind]) for kind in k}
        best = max(ags, key=lambda n: (ags[n]["pnl"] / max(ags[n].get("volume") or 1, 1)))
        panel("ANALYST NOTES", notes([
            f'HFT P&L <b class="{ui.cls_sign(pn["hft"])}">{pn["hft"]:+,.0f}</b> vs retail '
            f'<b class="{ui.cls_sign(pn["retail"])}">{pn["retail"]:+,.0f}</b> USD.',
            f'Skill only: HFT edge <b class="w">{tot["hft"]["edge"]:+,.0f}</b> vs retail <b class="w">{tot["retail"]["edge"]:+,.0f}</b>'
            f' → {"retail is paying HFT for immediacy" if tot["hft"]["edge"] > tot["retail"]["edge"] else "no transfer yet"}.',
            f'Fees paid, net of maker rebates: retail <b class="dn">{-tot["retail"]["fees"]:,.0f}</b>, HFT '
            f'<b class="w">{-tot["hft"]["fees"]:,.0f}</b> USD (the market maker earns rebates, the arbs pay taker fees).',
            f'Market/luck component: HFT {tot["hft"]["market"]:+,.0f}, retail {tot["retail"]["market"]:+,.0f} - this part'
            f' flips sign with the market; edge does not.',
            f'Best return per $ traded: <b class="amb">{best}</b>.']))


# ======================================================================== cost & toxicity
def cost(tel):
    ags = agents(tel)
    hz = list(config.MARKOUT_HORIZONS)
    c1, c2 = st.columns([1, 1])
    with c1:
        header("MARKOUT CURVES", "bps the price moved in your favour after you traded (+ = informed)")
        fig = go.Figure()
        for n, a in ags.items():
            mo = a.get("markout_bps") or {}
            fig.add_scatter(x=hz, y=[mo.get(h) for h in hz], name=n, mode="lines+markers",
                            line=dict(color=AGENT_COL.get(n), dash="solid" if a["kind"] == "hft" else "dot"))
        fig.add_hline(y=0, line_color="#444")
        chart(fig, "markouts", 300)
    with c2:
        header("WHO TRADES WITH WHOM", "aggressor (rows) × passive (cols), USD notional")
        fl = pd.DataFrame(tel.get("flow") or [], columns=["agg", "pas", "notional", "n"])
        if len(fl):
            m = fl.pivot_table(index="agg", columns="pas", values="notional", aggfunc="sum").fillna(0)
            fig = go.Figure(go.Heatmap(z=m.values, x=list(m.columns), y=list(m.index), text=(m.values / 1e3).round(0),
                                       texttemplate="%{text:,.0f}k", colorscale=[[0, ui.PANEL], [0.05, "#123a3a"], [1, ui.ACC]],
                                       showscale=False))
            fig.update_yaxes(side="left")
            chart(fig, "flowmap", 300, legend=False)

    c1, c2, c3 = st.columns([4, 3, 3])
    with c1:
        rows = []
        for n, a in ags.items():
            if a["kind"] != "retail" or not len(fl):
                continue
            mine = fl[fl["agg"] == n]
            tot = mine.notional.sum()
            mm = mine[mine.pas.str.startswith("hft")].notional.sum()
            mo = a.get("markout_bps") or {}
            rows.append([who(n), f"{tot / 1e3:,.0f}k", (f"{mm / tot * 100 if tot else 0:.0f}%", "cy"),
                         (fmt(mo.get("1s"), "{:+.2f}"), ui.cls_sign(mo.get("1s"), .1)),
                         (fmt(mo.get("30s"), "{:+.2f}"), ui.cls_sign(mo.get("30s"), .1)),
                         f"{a.get('maker_vol', 0) / max(a.get('volume') or 1, 1) * 100:.0f}%"])
        panel("RETAIL EXECUTION QUALITY", table(["PARTICIPANT", "AGGR VOL", "FILLED BY HFT", "MKO 1s", "MKO 30s", "PASSIVE"],
                                                rows), "internalisation")
        mm = ags.get("hft_mm", {})
        lat = ags.get("hft_latarb", {})
        panel("ANALYST NOTES", notes([
            f'Most informed flow: <b class="amb">{max(ags, key=lambda n: (ags[n].get("markout_bps") or {}).get("1s") or -99)}</b>'
            f' - whoever trades against it loses on average.',
            f'Most picked-off: <b class="amb">{min(ags, key=lambda n: (ags[n].get("markout_bps") or {}).get("1s") or 99)}</b>'
            f' - its resting/slow orders fill right before the price moves through them.',
            f'Market maker earns {fmt((mm.get("markout_bps") or {}).get("100ms"), "{:+.2f}")} bp at 100 ms'
            f' but {fmt((mm.get("markout_bps") or {}).get("30s"), "{:+.2f}")} bp at 30 s: spread capture minus adverse selection.',
            f'Lat-arb markout {fmt((lat.get("markout_bps") or {}).get("1s"), "{:+.2f}")} bp at 1 s = the lead-lag edge, captured'
            f' in under {fmt((lat.get("lat") or {}).get("t2t_ms", [None])[0], "{:.1f}")} ms tick-to-trade.']))
    with c2:
        header("MAKER vs TAKER", "USD volume")
        fig = go.Figure()
        names = list(ags)
        fig.add_bar(x=names, y=[ags[n].get("maker_vol", 0) for n in names], name="maker (passive)", marker_color="#29b6f6")
        fig.add_bar(x=names, y=[ags[n].get("taker_vol", 0) for n in names], name="taker (aggressive)", marker_color="#ff9100")
        fig.update_layout(barmode="stack")
        chart(fig, "mt", 280)
    with c3:
        tw = (ags.get("inst_twap") or {}).get("state") or {}
        pct = tw.get("progress_pct") or 0
        bar = ui.bar(pct, ui.NODE_COL["retail"])
        panel("ORDER TICKET  ·  inst_twap", table(["FIELD", "VALUE"], [
            ["PARENT", (tw.get("parent", "-"), "amb b")], ["PROGRESS", f"{pct}%"],
            ["SHORTFALL (live)", (fmt(tw.get("shortfall_bps"), "{:+.2f} bp"), ui.cls_sign(-(tw.get("shortfall_bps") or 0), .1))],
            ["LAST PARENT", fmt(tw.get("last_parent_shortfall_bps"), "{:+.2f} bp")],
            ["PARENTS DONE", tw.get("parents_done", 0)], ["ALGO", "TWAP 30 slices / 2 min"]], left=(0, 1)) + bar,
              "+ shortfall = paid more than arrival mid")


# ======================================================================== infrastructure
def infra(tel):
    ags = agents(tel)
    lat = C.latency()
    feed, relay, fh, rh, gaps = C.stats()
    colo, rel = an.pctl(lat["colo"], 50), an.pctl(lat["relay"], 50)
    gw = config.GATEWAY_LATENCY_MS

    def v(x, f="{:.2f}"):
        return f'<span class="up b">{fmt(x, f)} ms</span>'
    # The diagram is a plain-text template; spaces become &nbsp; and newlines <br> so no markdown/HTML
    # whitespace rule can mangle it. Live values are coloured spans filled in afterwards.
    template = """
 [FEED :5555]---- colo {colo} --->[EXCHANGE :5557]<--- gw {gwh} ---[HFT x3]
      |  {rate} msg/s                    |  matching, clearing          ^
      |                                  |  TEL/FILL :5558              |  md {colo}
      |                                  v                              |
      |                            [TERMINAL]  (this screen)
      v
 [RELAY :5556]--- WAN {rel} --->[RETAIL x3]--- gw {gwr} --->(exchange)
    loss {loss}  dropped {gaps}  queue {queue}"""
    body = html_lines(template).format(
        colo=v(colo), rel=v(rel), gwh=v(gw["hft"][0], "{:.1f}"), gwr=v(gw["retail"][0], "{:.0f}"),
        rate=fmt(feed and feed.get("rate"), "{:>6,.0f}").replace(" ", "&nbsp;"),  # padded: keeps the column aligned
        loss=fmt(relay and relay.get("drop"), "{:.1%}"),
        gaps=gaps, queue=fmt(relay and relay.get("queue"), "{}"))
    for box, cl in (("[FEED&nbsp;:5555]", "amb b"), ("[EXCHANGE&nbsp;:5557]", "amb b"), ("[RELAY&nbsp;:5556]", "amb b"),
                    ("[TERMINAL]", "amb b"), ("[HFT&nbsp;x3]", "cy b"), ("[RETAIL&nbsp;x3]", "ye b")):
        body = body.replace(box, f'<span class="{cl}">{box}</span>')
    topo = f'<div class="topo">{body}</div>'
    c1, c2 = st.columns([3, 2])
    with c1:
        panel("TOPOLOGY  ·  LIVE", topo, "one-way latencies, p50", raw=True)
    with c2:
        rows = [["feed → colo", fmt(colo), fmt(an.pctl(lat["colo"], 99), "{:.2f}"),
                 len(lat["colo"]), "0"],
                ["feed → relay → remote", fmt(rel, "{:.1f}"), fmt(an.pctl(lat["relay"], 99), "{:.1f}"), len(lat["relay"]),
                 f"{gaps}"],
                ["order gw · hft", f"{gw['hft'][0]:.2f}", f"±{gw['hft'][1]}", "-", "-"],
                ["order gw · retail", f"{gw['retail'][0]:.1f}", f"±{gw['retail'][1]}", "-", "-"]]
        panel("LINK STATS", table(["LINK", "p50 ms", "p99 ms", "MSGS/60s", "LOST"], rows))
        t2t = {k: [ags[n]["lat"]["t2t_ms"][0] for n in ags if ags[n]["kind"] == k and ags[n]["lat"]["t2t_ms"][0]]
               for k in ("hft", "retail")}
        hm, rm = (np.median(t2t[k]) if t2t[k] else None for k in ("hft", "retail"))
        stale = an.avg_abs_move_bps(C.quotes_df(LEAD), int(rm or 80))
        panel("ANALYST NOTES", notes([
            f'Tick-to-trade p50: HFT <b class="cy">{fmt(hm, "{:.2f}")} ms</b> vs retail <b class="ye">{fmt(rm, "{:.1f}")} ms</b>'
            f' → <b class="w">{(rm / hm) if hm and rm else 0:,.0f}x</b> speed advantage.',
            f'In retail\'s {fmt(rm, "{:.0f}")} ms reaction time BTC moves <b class="w">{fmt(stale, "{:.2f}")} bp</b> on average'
            f' - every retail quote/order is that stale when it lands.',
            f'Lead-lag window is 150-400 ms: wider than HFT reaction, narrower than retail\'s full loop'
            f' (md + think + order + report) → only colocated players can harvest it.',
            f'Relay lost {gaps} msgs; a lost quote leaves a remote book stale until the next update.']))

    c1, c2, c3 = st.columns(3)
    with c1:
        header("MARKET-DATA LATENCY DISTRIBUTION", "ms, last 60 s, log x")
        fig = go.Figure()
        for name, d, col in (("colo", lat["colo"], "#29b6f6"), ("via relay", lat["relay"], "#ffb300")):
            if d:
                fig.add_histogram(x=np.log10(np.clip(d, 0.01, None)), name=name, marker_color=col, opacity=.8, nbinsx=80)
        fig.update_xaxes(tickvals=[-2, -1, 0, 1, 2], ticktext=["0.01", "0.1", "1", "10", "100"])
        fig.update_layout(barmode="overlay", hovermode=False)
        chart(fig, "lathist", 260)
    with c2:
        header("TICK-TO-TRADE BREAKDOWN p50", "md + think + order path, ms (log)")
        fig = go.Figure()
        names = sorted(ags, key=lambda n: ags[n]["lat"]["t2t_ms"][0] or 0)
        for k, col in (("md_ms", "#29b6f6"), ("think_ms", "#b388ff"), ("ord_ms", "#ff9100")):
            fig.add_bar(y=names, x=[max(ags[n]["lat"][k][0] or 0, 0.001) for n in names], name=k[:-3], orientation="h",
                        marker_color=col)
        fig.update_layout(barmode="stack", hovermode="y unified")
        fig.update_xaxes(type="log")
        fig.update_yaxes(side="left")
        chart(fig, "t2t", 260)
    with c3:
        header("THROUGHPUT", "msg/s")
        fig = go.Figure()
        for name, hh, col in (("feed", fh, "#29b6f6"), ("relay", rh, "#ffb300")):
            if hh:
                fig.add_scatter(x=[pd.to_datetime(t, unit="s") for t, _ in hh], y=[m.get("rate") for _, m in hh],
                                name=name, mode="lines", line=dict(color=col))
        chart(fig, "tput", 260)
