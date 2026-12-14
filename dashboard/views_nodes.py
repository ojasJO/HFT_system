"""Infrastructure node consoles. Each one is laid out like the real tool that machine would run:

  overview   ops status board: every process, its host, pid, heartbeat, load and data age
  feed       feed handler console (colo-a): replay session, channels, outbound message log
  relay      link monitor (wan-b): link state, interface counters, forward / drop logs
  exchange   market operations (colo-a): instrument status, gateway sessions, book, engine log, risk

Every console has the same shape: the live part on the left (refreshes every second, st.fragment with
run_every) and an admin column on the right (its own fragment, so typing into a widget is never
interrupted by the refresh). Admin actions publish commands on the control bus via the collector.
"""
import time

import streamlit as st

import analytics as an
import collector
import ui
from hftsim import config
from ui import NODE_COL, panel, header, table, fmt, px, ts, who, titlebar, kv, log

C = collector.shared()
SYMS, LEAD = list(config.SYMBOLS), config.LEADER
HOST = config.BIND_HOST + (" (loopback)" if config.BIND_HOST.startswith("127.") else "")
# Simulated machine each process stands for. On one laptop they all share 127.0.0.1.
MACHINE = {"feed": "colo-a", "exchange": "colo-a", "relay": "wan-b", "hft_mm": "colo-a", "hft_latarb": "colo-a",
           "hft_statarb": "colo-a", "retail_momo": "client-1", "retail_dips": "client-2", "inst_twap": "client-3"}


def send(target, cmd, label=None, **args):
    if C.send(target, cmd, **args):
        st.toast(f"→ {target}: {label or cmd}")
    else:
        st.toast(C.ctl_error or "control bus unavailable")


def uptime(sec):
    sec = int(sec or 0)
    return f"{sec // 3600:02d}:{sec // 60 % 60:02d}:{sec % 60:02d}"


def command_log(target=None, n=8, color=None):
    """Admin audit trail: commands sent from this console and the node's reply once it has applied them."""
    rows = []
    for c in C.commands(target, n):
        args = " ".join(f"{k}={v}" for k, v in c["args"].items())
        ok = c["status"] == "applied"
        line = [(ui.ts(c["t"] * 1e9, ms=False), 9, "dim")]
        if target is None:
            line.append((c["target"], 12, "w"))
        line += [(f'{c["cmd"]} {args}'.strip(), 0, "")]
        rows.append(line)
        rows.append([("", 9, ""), (("OK  " + (c["reply"] or "")) if ok else "PENDING", 0, "up" if ok else "ye")])
    body = log(rows, 150 if target is None else 200)
    if C.ctl_error:
        body = f'<span class="dn">{ui.esc(C.ctl_error)}</span>'
    panel("ADMIN AUDIT", body, f"ctl :{config.CTRL_PORT}", color=color)


@st.fragment(run_every=1.0)
def log_live(target, color):
    command_log(target, 10, color)


# ======================================================================== overview: ops status board
@st.fragment(run_every=1.0)
def overview_live():
    tel = C.latest_tel() or {}
    feed, relay, *_ = C.stats()
    s = C.status()
    ags = tel.get("agents") or {}
    ex = tel.get("exchange") or {}
    now = time.time()
    col = NODE_COL["system"]
    n_up = sum(bool(x) for x in (s.get("FEED"), s.get("RELAY"), s.get("TEL"))) + sum(a["connected"] for a in ags.values())
    total = 3 + len(ags)
    titlebar("HFTSIM", "OPS STATUS BOARD", col, (f"{n_up}/{total} UP", "on" if n_up == total else "warn"),
             [("site", "sim-dc1"), ("network", HOST), ("session up", uptime(tel.get("uptime_s")))])

    def age(t_ns):
        return f"{now - t_ns / 1e9:.1f}s" if t_ns else "-"

    def state(ok, bad="DOWN"):
        return ("UP", "up") if ok else (bad, "dn")

    f, r = feed or {}, relay or {}
    lat = C.latency(10)
    rows = [[("feed", "", f"color:{NODE_COL['feed']}"), MACHINE["feed"], "hftsim.feed", f.get("pid", "-"),
             f"PUB :{config.FEED_PORT}", ("PAUSED", "ye") if f.get("paused") else state(s.get("FEED")),
             f"{fmt(f.get('rate'), '{:,.0f}')} msg/s", f"seq {fmt(f.get('seq'), '{:,}')}", "0.00", age(f.get("t"))],
            [("relay", "", f"color:{NODE_COL['relay']}"), MACHINE["relay"], "hftsim.relay", r.get("pid", "-"),
             f"PUB :{config.RELAY_PORT}", ("LINK DOWN", "dn") if r.get("outage_s") else state(s.get("RELAY")),
             f"{fmt(r.get('rate'), '{:,.0f}')} msg/s", f"q {r.get('queue', '-')} · lost {fmt(r.get('dropped'), '{:,}')}",
             fmt(an.pctl(lat["relay"], .5), "{:.1f}"), age(r.get("t"))],
            [("exchange", "", f"color:{NODE_COL['exchange']}"), MACHINE["exchange"], "hftsim.exchange",
             ex.get("pid", "-"), f"ROUTER :{config.ORDER_PORT}",
             ("HALTED", "dn") if ex.get("halted") else state(s.get("TEL")),
             f"{ex.get('msgs_in', 0):,} in / {ex.get('msgs_out', 0):,} out", f"{ex.get('resting', 0)} resting",
             fmt(an.pctl(lat["colo"], .5), "{:.2f}"), age(tel.get("t"))]]
    for n, a in sorted(ags.items(), key=lambda kv_: (kv_[1]["kind"], kv_[0])):
        ctl = a.get("ctl") or {}
        md = sorted(v[3] for v in (a.get("view") or {}).values())
        stt = ("KILLED", "dn") if a.get("killed") else ("STOPPED", "ye") if ctl.get("paused") else state(a.get("connected"))
        rows.append([who(n), MACHINE.get(n, "?"), f"hftsim.agents {n}", ctl.get("pid", "-"),
                     f"DEALER → :{config.ORDER_PORT}", stt, f"{a['n_orders']:,} ord · {a['n_fills']:,} fills",
                     f"{a.get('open_orders', 0)} open", fmt(md[len(md) // 2] if md else None, "{:.2f}"),
                     age(a.get("hb_t"))])
    panel("PROCESSES", table(["NODE", "HOST", "PROCESS", "PID", "ENDPOINT", "STATE", "ACTIVITY", "", "MD AGE ms",
                              "LAST HB"], rows, left=(0, 1, 2, 4, 5, 6, 7)),
          "md age = feed send → process receive", color=col)

    c1, c2 = st.columns([3, 2])
    with c1:
        lvl = {"alert": "dn", "warn": "ye", "good": "up", "info": "w"}
        tag = {"alert": "ALERT", "warn": "WARN", "good": "INFO", "info": "INFO"}
        lines = [[(ui.ts(t * 1e9), 13, "dim"), (tag.get(l, "INFO"), 7, lvl.get(l, "")), (txt, 0, "")]
                 for t, l, txt in C.events_list(40)]
        panel("EVENT LOG", log(lines, 330), "newest first", color=col)
    with c2:
        rows = []
        for sym in SYMS:
            x = (tel.get("symbols") or {}).get(sym) or {}
            rows.append([(sym, "amb"), ("HALT", "dn") if ex.get("halted") else ("OPEN", "up"),
                         px(sym, x.get("bid")), px(sym, x.get("ask")), fmt(x.get("spread_bps"), "{:.2f}")])
        panel("MARKET STATUS", table(["INSTRUMENT", "STATE", "BID", "ASK", "SPRD bp"], rows), color=col)
        command_log(None, 6, col)


def overview():
    overview_live()


# ======================================================================== feed handler
@st.fragment(run_every=1.0)
def feed_live():
    feed, *_ = C.stats()
    up = C.status().get("FEED")
    col = NODE_COL["feed"]
    f = feed or {}
    status = ("DOWN", "off") if not up else ("PAUSED", "warn") if f.get("paused") else ("PUBLISHING", "on")
    titlebar("FEED HANDLER", "REPLAY · MARKET DATA OUT", col, status,
             [("host", MACHINE["feed"]), ("ip", HOST), ("pid", f.get("pid", "-")), ("bind", f"PUB :{config.FEED_PORT}")])
    if not feed:
        return panel("NO STATUS", '<span class="dim">no STAT.FEED received - process not running?</span>', color=col)
    span = f.get("span_s") or 1
    c1, c2, c3 = st.columns([1.1, 1.1, 1.3])
    with c1:
        panel("SESSION", kv([
            ("state", "PAUSED" if f["paused"] else "RUNNING", "ye" if f["paused"] else "up"),
            ("source", "data/quotes.csv + trades.csv"),
            ("records", f"{f['rows']:,} ({span / 60:.0f} min)"),
            ("position", f"{f['row']:,}  ({f['progress'] * 100:.1f}%)"),
            ("loop", f["loop"]),
            ("data clock", ui.ts(f["data_ts"] * 1e9)),
            ("replay speed", f"{f['speed']:g}x")]), color=col)
    with c2:
        off = f.get("offset_bp") or {}
        panel("OUTPUT", kv([
            ("out seq", f"{f['seq']:,}"),
            ("rate", f"{f['rate']:,.0f} msg/s"),
            ("topics", "Q.<sym>  T.<sym>  STAT.FEED"),
            ("stamps", "seq (global) · tf (send ns)"),
            ("price adj BTC", f"{off.get(LEAD, 0):+.2f} bp", ui.cls_sign(off.get(LEAD, 0), .01)),
            ("events injected", f["shocks"]),
            ("status interval", "500 ms")]), color=col)
    with c3:
        rows = []
        for s in SYMS:
            q_, t_ = (f.get("counts") or {}).get(s, [0, 0])
            o = (f.get("offset_bp") or {}).get(s, 0)
            rows.append([(s, "amb"), f"{q_:,}", f"{t_:,}", px(s, (f.get("last_px") or {}).get(s)),
                         (f"{o:+.2f}", ui.cls_sign(o, .01))])
        panel("CHANNELS", table(["SYMBOL", "QUOTES", "TRADES", "LAST MID", "ADJ bp"], rows), color=col)
    lines = []
    for m in reversed(f.get("tape") or []):
        s = m["s"]
        if m["k"] == "Q":
            body = [(px(s, m["b"]), 12, "up"), (px(s, m["a"]), 12, "dn"), (f"{m['bs']:.4f} x {m['as']:.4f}", 0, "dim")]
        else:
            body = [(px(s, m["p"]), 12, "w"), ("", 12, ""), (f"qty {m['q']:.4f}", 0, "dim")]
        lines.append([(ts(m["tf"]), 14, "dim"), ("PUB", 5, ""), (f"seq={m['seq']}", 13, ""),
                      (f"{m['k']}.{s}", 11, "amb")] + body)
    panel("OUTBOUND MESSAGE LOG", log(lines, 340), "last 15 published", color=col)


@st.fragment
def feed_controls():
    col = NODE_COL["feed"]
    header("ADMIN · feed handler", "", col)
    c1, c2 = st.columns(2)
    if c1.button("Pause", key="f_pause", width="stretch"):
        send("feed", "pause")
    if c2.button("Resume", key="f_resume", width="stretch"):
        send("feed", "resume")
    if st.button("Rewind to start of file", key="f_restart", width="stretch"):
        send("feed", "restart")
    sp = st.select_slider("Replay speed", [0.25, 0.5, 1.0, 2.0, 5.0, 10.0], value=1.0, key="f_speed",
                          format_func=lambda v: f"{v:g}x")
    if st.button("Set speed", key="f_speed_go", width="stretch"):
        send("feed", "speed", f"speed {sp:g}x", x=sp)
    st.markdown('<div class="navh" style="margin-left:0">Inject event · BTC gap (bp)</div>', unsafe_allow_html=True)
    cols = st.columns(4)
    for c, bp in zip(cols, (-20, -10, 10, 20)):
        if c.button(f"{bp:+d}", key=f"f_shock{bp}", width="stretch"):
            send("feed", "shock", f"gap {bp:+d} bp", bp=bp)
    if st.button("Clear price adjustments", key="f_clear", width="stretch"):
        send("feed", "clear_shocks")


def feed():
    left, right = st.columns([4, 1.15])
    with right:
        feed_controls()
        log_live("feed", NODE_COL["feed"])
    with left:
        feed_live()


# ======================================================================== relay: link monitor
@st.fragment(run_every=1.0)
def relay_live():
    _, relay, *_ = C.stats()
    up = C.status().get("RELAY")
    col = NODE_COL["relay"]
    r = relay or {}
    status = ("DOWN", "off") if not up else (f"LINK DOWN {r.get('outage_s')}s", "off") if r.get("outage_s") \
        else ("LINK UP", "on")
    titlebar("LINK MONITOR", "WAN01 · FEED → REMOTE CLIENTS", col, status,
             [("host", MACHINE["relay"]), ("ip", HOST), ("pid", r.get("pid", "-")), ("bind", f"PUB :{config.RELAY_PORT}")])
    if not relay:
        return panel("NO STATUS", '<span class="dim">no STAT.RELAY received - process not running?</span>', color=col)
    held = r.get("held_ms") or [None, None]
    lat = C.latency(10)["relay"]
    c1, c2, c3 = st.columns(3)
    with c1:
        panel("LINK", kv([
            ("state", "DOWN" if r["outage_s"] else "UP", "dn" if r["outage_s"] else "up"),
            ("upstream", config.feed_addr()),
            ("downstream", f"PUB :{config.RELAY_PORT} · 3 clients"),
            ("delay (cfg)", f"{r['delay_ms']:g} ms ± {r['jitter_ms']:g}"),
            ("loss (cfg)", f"{r['drop']:.2%}"),
            ("ordering", "FIFO")]), color=col)
    with c2:
        panel("COUNTERS", kv([
            ("rx msgs", f"{r['received']:,}"),
            ("tx msgs", f"{r['fwd']:,}"),
            ("dropped", f"{r['dropped']:,}", "dn" if r["dropped"] else ""),
            ("  in outages", f"{r['outage_lost']:,}"),
            ("loss rate", f"{r['dropped'] / max(1, r['received']):.3%}"),
            ("tx rate", f"{r['rate']:,.0f} msg/s")]), color=col)
    with c3:
        panel("LATENCY", kv([
            ("in-flight queue", f"{r['queue']} msgs"),
            ("hold p50", f"{fmt(held[0], '{:.1f}')} ms"),
            ("hold p99", f"{fmt(held[1], '{:.1f}')} ms"),
            ("feed → client p50", f"{fmt(an.pctl(lat, .5), '{:.1f}')} ms"),
            ("feed → client p99", f"{fmt(an.pctl(lat, .99), '{:.1f}')} ms"),
            ("sample", f"{len(lat):,} msgs / 10 s")]), color=col)
    c1, c2 = st.columns([2.2, 1])
    with c1:
        lines = []
        for m in reversed(r.get("tape") or []):
            s = m["s"]
            val = f"{px(s, m['b'])}/{px(s, m['a'])}" if m["k"] == "Q" else f"{px(s, m['p'])} x {m['q']:.4f}"
            lines.append([(ts(m["tr"]), 14, "dim"), ("FWD", 5, "up"), (f"seq={m['seq']}", 13, ""),
                          (f"{m['k']}.{s}", 11, "amb"), (val, 24, ""), (f"held {m['held_ms']:.1f}ms", 14, "w"),
                          (f"age {(m['tr'] - m['tf']) / 1e6:.1f}ms", 0, "dim")])
        panel("FORWARD LOG", log(lines, 340), "last 15 sent downstream", color=col)
    with c2:
        lines = [[("DROP", 5, "dn"), (f"seq={q}", 13, ""), (s, 9, "amb"), (why, 0, "dn" if why == "outage" else "ye")]
                 for q, s, why in reversed(r.get("lost") or [])]
        panel("DROP LOG", log(lines, 340), "last 15", color=col)


@st.fragment
def relay_controls():
    col = NODE_COL["relay"]
    header("ADMIN · link", "", col)
    d = st.slider("Delay ms", 0, 300, int(config.RELAY_DELAY_MS), 5, key="r_delay")
    j = st.slider("Jitter ms", 0, 100, int(config.RELAY_JITTER_MS), 5, key="r_jit")
    p = st.slider("Packet loss %", 0.0, 10.0, config.RELAY_DROP * 100, 0.1, key="r_drop")
    if st.button("Apply link profile", key="r_apply", width="stretch", type="primary"):
        send("relay", "link", f"{d}±{j} ms, {p:.1f}% loss", delay_ms=d, jitter_ms=j, drop=p / 100)
    st.markdown('<div class="navh" style="margin-left:0">Take link down</div>', unsafe_allow_html=True)
    cols = st.columns(3)
    for c, s in zip(cols, (2, 5, 10)):
        if c.button(f"{s}s", key=f"r_out{s}", width="stretch"):
            send("relay", "outage", f"down {s}s", s=s)
    if st.button("Flush in-flight queue", key="r_flush", width="stretch"):
        send("relay", "flush")


def relay():
    left, right = st.columns([4, 1.15])
    with right:
        relay_controls()
        log_live("relay", NODE_COL["relay"])
    with left:
        relay_live()


# ======================================================================== exchange: market operations
def engine_lines(ex, keep, n=24):
    """Matching-engine log: each order's arrival, every execution and its final state, plus street sweeps."""
    ev = []
    for tr in ex.get("trace") or []:
        if not keep(tr["who"]):
            continue
        s, t0 = tr["s"], tr["t"]
        typ = "MKT" if tr["px"] is None else f"LMT {px(s, tr['px'])}"
        ev.append((t0, 0, [(ts(t0), 14, "dim"), ("NEW", 6, "w"), (tr["who"], 13, ""),
                           (tr["cid"].split("-")[-1], 6, "dim"),
                           ("BUY" if tr["side"] == "B" else "SELL", 5, "up" if tr["side"] == "B" else "dn"),
                           (f"{tr['qty']:.5g}", 11, ""), (s, 9, "amb"), (f"{typ} {tr.get('tif') or ''}", 20, ""),
                           (f"wire {fmt(tr.get('wire_ms'), '{:.2f}')}ms", 0, "dim")]))
        for i, (p_, q_, c) in enumerate(tr["steps"]):
            ev.append((t0, 1 + i, [("", 14, ""), ("EXEC", 6, "up"), ("", 13, ""), ("", 6, ""), ("", 5, ""),
                                   (f"{q_:.5g}", 11, "w"), (f"@ {px(s, p_)}", 18, "w"), (f"vs {c}", 0, "dim")]))
        res = tr["res"]
        rc = "dn" if res.startswith("REJ") else "up" if res == "FILLED" else "ye" if "PARTIAL" in res else "dim"
        ev.append((t0, 99, [("", 14, ""), ("STATE", 6, rc), ("", 13, ""), ("", 6, ""), ("", 5, ""), (res, 0, rc)]))
    for t_, owner, s, side, p_, q_ in ex.get("sweeps") or []:
        if keep(owner):
            ev.append((t_, 0, [(ts(t_), 14, "dim"), ("SWEEP", 6, "ye"), (owner, 13, ""), ("", 6, ""),
                               ("BUY" if side == "B" else "SELL", 5, "up" if side == "B" else "dn"),
                               (f"{q_:.5g}", 11, ""), (s, 9, "amb"), (f"resting @ {px(s, p_)} hit by street", 0, "dim")]))
    # newest order first, but each order's own lines stay in NEW -> EXEC -> STATE order
    ev.sort(key=lambda e: (-e[0], e[1]))
    return [e[2] for e in ev[:n * 3]]


@st.fragment(run_every=1.0)
def exchange_live():
    tel = C.latest_tel()
    col = NODE_COL["exchange"]
    up = C.status().get("TEL")
    ex = (tel or {}).get("exchange") or {}
    status = ("DOWN", "off") if not up else ("MARKET HALTED", "off") if ex.get("halted") else ("MARKET OPEN", "on")
    titlebar("MATCHING ENGINE", "MARKET OPERATIONS", col, status,
             [("host", MACHINE["exchange"]), ("ip", HOST), ("pid", ex.get("pid", "-")),
              ("bind", f"ROUTER :{config.ORDER_PORT}"), ("up", uptime((tel or {}).get("uptime_s")))])
    if not tel or not ex:
        return panel("NO STATUS", '<span class="dim">no telemetry - exchange not running?</span>', color=col)
    ags = tel["agents"]
    f = C.fills_df()
    rows = []
    for s in SYMS:
        x = tel["symbols"][s]
        fs = f[f.s == s] if len(f) else f
        rows.append([(s, "amb"), ("HALT", "dn") if ex["halted"] else ("OPEN", "up"), (px(s, x["bid"]), "up"),
                     (px(s, x["ask"]), "dn"), px(s, x.get("last")), fmt(x.get("spread_bps"), "{:.2f}"),
                     len(x["book"]["bids"]), len(x["book"]["asks"]), f"{len(fs):,}",
                     f"{fs.notional.sum() / 1e6 if len(fs) else 0:,.2f}M"])
    c1, c2 = st.columns([1.25, 1])
    with c1:
        panel("INSTRUMENTS", table(["SYMBOL", "STATE", "BID", "ASK", "LAST", "SPRD bp", "BID LVL", "ASK LVL", "TRADES",
                                    "VOLUME"], rows), "BID/ASK = street quote", color=col)
    with c2:
        panel("ENGINE", kv([
            ("msgs in / out", f"{ex['msgs_in']:,} / {ex['msgs_out']:,}"),
            ("gateway queue", ex["gw_queue"]),
            ("resting orders", ex["resting"]),
            ("position limit", f"${ex['max_pos']:,.0f} / symbol"),
            ("gateway latency", f"hft {ex['gw_ms']['hft'][0]:g} ms · retail {ex['gw_ms']['retail'][0]:g} ms"),
            ("fees", f"taker {ex['fees_bps'][0]} bp · maker -{ex['fees_bps'][1]} bp")]), color=col)

    rows = []
    for n, a in sorted(ags.items(), key=lambda kv_: (kv_[1]["kind"], kv_[0])):
        worst = max([abs(q) * tel["symbols"][s]["mid"] for s, q in (a.get("pos") or {}).items()] + [0])
        use = worst / ex["max_pos"] * 100
        state = ("KILLED", "dn b") if a.get("killed") else ("LOGGED ON", "up") if a.get("connected") else ("OFFLINE", "dn")
        ordl = (a.get("lat") or {}).get("ord_ms", [None])[0]
        rows.append([who(n), (a["kind"].upper(), "cy" if a["kind"] == "hft" else "ye"), state, f"{a['n_orders']:,}",
                     f"{a['n_cancels']:,}", f"{a['n_fills']:,}", (a["n_rejects"], "dn" if a["n_rejects"] else ""),
                     a.get("open_orders", 0), f"{worst / 1e3:,.0f}k",
                     (f"{use:.0f}%", "dn" if use > 85 else "ye" if use > 60 else ""), fmt(ordl, "{:.2f}")])
    panel("GATEWAY SESSIONS", table(["SESSION", "TIER", "STATE", "ORDERS", "CANCELS", "FILLS", "REJ", "OPEN",
                                     "MAX POS", "LIMIT USE", "ORD LAT ms"], rows, left=(0, 1, 2)), color=col)

    c1, c2 = st.columns([1, 2.3])
    with c1:
        sym = st.radio("book", SYMS, horizontal=True, key="ex_sym", format_func=lambda s: s[:-4])
        x = tel["symbols"][sym]
        rows = [[("INT", "cy"), (px(sym, p_), "dn"), f"{q_:.4f}", n] for p_, q_, n in reversed(x["book"]["asks"])]
        rows += [[("STREET", "dim"), (px(sym, x["ask"]), "dn"), f"{x['asz']:.4f}", "-"],
                 [("STREET", "dim"), (px(sym, x["bid"]), "up"), f"{x['bsz']:.4f}", "-"]]
        rows += [[("INT", "cy"), (px(sym, p_), "up"), f"{q_:.4f}", n] for p_, q_, n in x["book"]["bids"]]
        panel(f"ORDER BOOK · {sym}", table(["SRC", "PRICE", "SIZE", "ORD"], rows), color=col)
    with c2:
        pick = st.radio("trace", ["all but hft_mm", "all"] + sorted(ags), horizontal=True, key="ex_trace")
        keep = (lambda n: n != "hft_mm") if pick == "all but hft_mm" else (lambda n: True) if pick == "all" \
            else (lambda n: n == pick)
        panel("ENGINE LOG", log(engine_lines(ex, keep), 360), "NEW → EXEC vs counterparty → STATE", color=col)


@st.fragment
def exchange_controls():
    col = NODE_COL["exchange"]
    header("ADMIN · market operations", "", col)
    c1, c2 = st.columns(2)
    if c1.button("Halt market", key="x_halt", width="stretch"):
        send("exchange", "halt", "halt trading")
    if c2.button("Resume", key="x_resume", width="stretch"):
        send("exchange", "resume", "resume trading")
    if st.button("Mass cancel (all resting)", key="x_cxl", width="stretch"):
        send("exchange", "cancel_all")
    lim = st.slider("Position limit $k / symbol", 25, 500, int(config.MAX_POS_NOTIONAL / 1e3), 25, key="x_lim")
    if st.button("Set limit", key="x_lim_go", width="stretch"):
        send("exchange", "risk", f"limit ${lim}k", max_pos=lim * 1e3)
    gh = st.select_slider("HFT gateway ms", [0.05, 0.1, 0.5, 1.0, 5.0, 10.0], value=0.1, key="x_gwh")
    gr = st.select_slider("Retail gateway ms", [0.1, 1.0, 5.0, 10.0, 30.0, 60.0, 100.0], value=30.0, key="x_gwr")
    if st.button("Set gateway latency", key="x_gw_go", width="stretch"):
        send("exchange", "gateway", f"hft {gh:g} ms", tier="hft", ms=gh)
        send("exchange", "gateway", f"retail {gr:g} ms", tier="retail", ms=gr)
    names = sorted(((C.latest_tel() or {}).get("agents") or {}))
    who_ = st.selectbox("Session kill switch", names, key="x_kill_who") if names else None
    c1, c2 = st.columns(2)
    if who_ and c1.button("Kill", key="x_kill", width="stretch"):
        send("exchange", "kill", f"kill {who_}", agent=who_)
    if who_ and c2.button("Release", key="x_unkill", width="stretch"):
        send("exchange", "unkill", f"release {who_}", agent=who_)


def exchange():
    left, right = st.columns([4, 1.15])
    with right:
        exchange_controls()
        log_live("exchange", NODE_COL["exchange"])
    with left:
        exchange_live()
