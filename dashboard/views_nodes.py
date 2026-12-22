"""Infrastructure screens. Each looks like the software that machine would really run:

  overview   noc status page (network monitoring): one row per service, OK / WARNING / CRITICAL
  feed       ssh + tmux on colo-a: the feed daemon's console on the left, an admin shell on the right
             where you type feedctl commands (pause, speed, gap ...)
  relay      ssh + tmux on wan-b: `watch` over the link stats (netem style), admin shell with tc / ip
  exchange   the market operations desktop app on colo-a: market watch, sessions, order log,
             time & sales, risk controls

Live parts are st.fragment(run_every=1.0); inputs live in their own fragments so typing is never
interrupted. Every admin action is published on the control bus through the collector.
"""
import re
import time
from datetime import datetime

import streamlit as st

import analytics as an
import collector
import skins
from hftsim import config
from skins import e, span, rows_table
from ui import px, fmt, ts

C = collector.shared()
SYMS, LEAD = list(config.SYMBOLS), config.LEADER
HOST = config.BIND_HOST
# Machine each process stands for in the simulated network. On one laptop they all share 127.0.0.1.
MACHINE = {"feed": "colo-a", "exchange": "colo-a", "relay": "wan-b", "hft_mm": "colo-a", "hft_latarb": "colo-a",
           "hft_statarb": "colo-a", "retail_momo": "client-1", "retail_dips": "client-2", "inst_twap": "client-3",
           "retail_arb": "client-4"}


def send(target, cmd, **args):
    ok = C.send(target, cmd, **args)
    if not ok:
        st.toast(C.ctl_error or "control bus unavailable")
    return ok


def uptime(sec):
    sec = int(sec or 0)
    return f"{sec // 3600:02d}:{sec // 60 % 60:02d}:{sec % 60:02d}"


def pad(text, w, right=False):
    text = str(text)
    return text.rjust(w) if right else text.ljust(w)


def hms(t_ns, digits=6):
    s = datetime.fromtimestamp(t_ns / 1e9).strftime("%H:%M:%S.%f")
    return s[:9 + digits] if digits else s[:8]


def args_text(args):
    return " ".join(f"{k}={v}" for k, v in args.items() if not k.startswith("_"))


# ============================================================================ NOC status page
def _svc_duration(key, state):
    """Remember since when each service has been in its current state (for the Duration column)."""
    mem = st.session_state.setdefault("nms_since", {})
    if mem.get(key, (None,))[0] != state:
        mem[key] = (state, time.time())
    d = int(time.time() - mem[key][1])
    return f"{d // 3600}h {d // 60 % 60}m {d % 60}s"


def services(tel, f, r, s, lat):
    """(host, service, state, last check ns, status text) for every monitored service."""
    ags = tel.get("agents") or {}
    ex = tel.get("exchange") or {}
    now = time.time()
    out = []
    if not s.get("FEED"):
        out.append(("colo-a", "feedd", "CRITICAL", None, f"CRITICAL - no status from feed daemon on :{config.FEED_PORT}"))
    else:
        stt = "WARNING" if f.get("paused") else "OK"
        out.append(("colo-a", "feedd", stt, f.get("t"), f"{stt} - {'PAUSED' if f.get('paused') else 'publishing'} "
                    f"{f.get('rate', 0):,.0f} msg/s, seq {f.get('seq', 0):,}, replay {f.get('speed', 1):g}x, "
                    f"{f.get('progress', 0) * 100:.1f}% of capture"))
        p50, p99 = an.pctl(lat["colo"], 50), an.pctl(lat["colo"], 99)
        out.append(("colo-a", "md latency colo", "PENDING" if p99 is None else "OK" if p99 < 5 else "WARNING", f.get("t"),
                    f"feed -> colo p50 {fmt(p50, '{:.3f}')} ms, p99 {fmt(p99, '{:.3f}')} ms"))
    if not s.get("TEL"):
        out.append(("colo-a", "match01", "CRITICAL", None, "CRITICAL - no telemetry from matching engine"))
    else:
        stt = "CRITICAL" if ex.get("halted") else "OK"
        out.append(("colo-a", "match01", stt, tel.get("t"),
                    f"{stt} - {'MARKET HALTED' if ex.get('halted') else 'market open'}, "
                    f"{sum(a['connected'] for a in ags.values())}/{len(ags)} sessions, {ex.get('msgs_in', 0):,} msgs in, "
                    f"{ex.get('resting', 0)} resting, gw queue {ex.get('gw_queue', 0)}"))
    if not s.get("RELAY"):
        out.append(("wan-b", "relayd", "CRITICAL", None, "CRITICAL - no status from relay"))
    else:
        loss = r.get("dropped", 0) / max(1, r.get("received", 1))
        stt = "CRITICAL" if r.get("outage_s") else "WARNING" if r.get("drop", 0) > 0.02 else "OK"
        held = r.get("held_ms") or [None, None]
        out.append(("wan-b", "relayd", stt, r.get("t"),
                    f"{stt} - link {'DOWN %ss' % r['outage_s'] if r.get('outage_s') else 'up'}, "
                    f"fwd {r.get('rate', 0):,.0f} msg/s, lost {r.get('dropped', 0):,} ({loss:.2%}), "
                    f"queue {r.get('queue', 0)}, hold p50 {fmt(held[0], '{:.1f}')} ms"))
        p50, p99 = an.pctl(lat["relay"], 50), an.pctl(lat["relay"], 99)
        out.append(("wan-b", "md latency wan", "PENDING" if p99 is None else "OK" if p99 < 250 else "WARNING", r.get("t"),
                    f"feed -> client p50 {fmt(p50, '{:.1f}')} ms, p99 {fmt(p99, '{:.1f}')} ms"))
    for n, a in sorted(ags.items(), key=lambda kv: (MACHINE.get(kv[0], "z"), kv[0])):
        ctl = a.get("ctl") or {}
        host = MACHINE.get(n, "?")
        if not a.get("connected"):
            stt, txt = "CRITICAL", "CRITICAL - heartbeat lost"
        elif a.get("killed"):
            stt, txt = "CRITICAL", "CRITICAL - session killed by exchange"
        elif ctl.get("paused"):
            stt, txt = "WARNING", "WARNING - strategy stopped by operator"
        else:
            stt, txt = "OK", "OK - running"
        hb_age = (now - a["hb_t"] / 1e9) if a.get("hb_t") else None
        out.append((host, n, stt, a.get("hb_t"), f"{txt}, pid {ctl.get('pid', '?')}, hb {fmt(hb_age, '{:.1f}')}s ago, "
                    f"{a['n_orders']:,} orders, {a['n_fills']:,} fills, {a.get('open_orders', 0)} open"))
        worst = max([abs(q) * (tel["symbols"][sy].get("mid") or 0) for sy, q in (a.get("pos") or {}).items()] + [0])
        use = worst / (ex.get("max_pos") or config.MAX_POS_NOTIONAL)
        out.append((host, f"{n} risk", "CRITICAL" if use > .9 else "WARNING" if use > .7 else "OK", tel.get("t"),
                    f"position limit use {use:.0%} (largest ${worst:,.0f}), rejects {a['n_rejects']}"))
    order = {"colo-a": 0, "wan-b": 1}
    return sorted(out, key=lambda x: (order.get(x[0], 2), x[0]))     # stable: keeps service order per host


@st.fragment(run_every=1.0)
def overview_live():
    tel = C.latest_tel() or {}
    feed, relay, *_ = C.stats()
    svc = services(tel, feed or {}, relay or {}, C.status(), C.latency(10))

    def when(t_ns):
        return datetime.fromtimestamp(t_ns / 1e9).strftime("%d-%m-%Y %H:%M:%S") if t_ns else "N/A"

    hosts = sorted({h for h, *_ in svc})
    totals = {k: sum(1 for x in svc if x[2] == k) for k in ("OK", "WARNING", "CRITICAL", "PENDING")}
    rows, last = [], None
    for host, name, stt, t, info in svc:
        rows.append(f'<tr><td>{"<b>" + e(host) + "</b>" if host != last else ""}</td><td>{e(name)}</td>'
                    f'<td class="{stt}">{stt}</td><td class="mono">{when(t)}</td><td>{_svc_duration(host + name, stt)}</td>'
                    f'<td>1/3</td><td>{e(info)}</td></tr>')
        last = host
    tot = "".join(f'<td class="{k}">{v} {k.title()}</td>' for k, v in totals.items())
    hup = sum(1 for h in hosts if any(x[0] == h and x[2] != "CRITICAL" for x in svc))
    lvl = {"alert": "WARNING", "warn": "WARNING", "good": "OK", "info": "OK"}
    ev = "".join(f'<tr><td class="mono">{datetime.fromtimestamp(t).strftime("%H:%M:%S.%f")[:-3]}</td>'
                 f'<td class="{lvl.get(l, "OK")}">{lvl.get(l, "OK")}</td><td>{e(txt)}</td></tr>'
                 for t, l, txt in C.events_list(25))
    cmd = "".join(f'<tr><td class="mono">{datetime.fromtimestamp(c["t"]).strftime("%H:%M:%S")}</td><td>{e(c.get("by", "?"))}</td><td>{e(c["target"])}</td>'
                  f'<td class="mono">{e(c["cmd"])} {e(args_text(c["args"]))}</td>'
                  f'<td class="{ {"applied": "OK", "sent": "PENDING"}.get(c["status"], "CRITICAL") }">{e(c["status"].upper())}</td>'
                  f'<td>{e(c["reply"] or "")}</td></tr>' for c in C.commands(None, 10))
    st.html(f"""<div class="nms">
<div class="hdr"><div><div class="title">Current Network Status</div>
<div class="sub">Last Updated: {datetime.now().strftime("%a %b %d %H:%M:%S %Y")}<br>Updated every 1 seconds<br>
Logged in as noc - all nodes on {e(HOST)}</div></div>
<table style="width:auto"><tr><th colspan="2">Host Status Totals</th></tr><tr class="totals">
<td class="OK">{hup} Up</td><td class="{'CRITICAL' if hup < len(hosts) else 'PENDING'}">{len(hosts) - hup} Down</td></tr></table>
<table style="width:auto"><tr><th colspan="4">Service Status Totals</th></tr><tr class="totals">{tot}</tr></table></div>
<div class="sect">Service Status Details For All Hosts</div>
<table><tr><th>Host</th><th>Service</th><th>Status</th><th>Last Check</th><th>Duration</th><th>Attempt</th>
<th>Status Information</th></tr>{"".join(rows)}</table>
<div style="display:flex; gap:14px"><div style="flex:3"><div class="sect">Alert History (most recent first)</div>
<table><tr><th>Time</th><th>State</th><th>Message</th></tr>{ev or '<tr><td colspan="3">no alerts</td></tr>'}</table></div>
<div style="flex:2"><div class="sect">External Commands</div>
<table><tr><th>Time</th><th>From</th><th>Target</th><th>Command</th><th>Result</th><th>Reply</th></tr>
{cmd or '<tr><td colspan="6">no commands submitted</td></tr>'}</table></div></div></div>""")


def overview():
    skins.use("nms")
    overview_live()


# ============================================================================ terminals (feed / relay)
def term(lines, height=None):
    """Terminal text. With a height, the text sits at the bottom like a shell that has scrolled."""
    body = "\n".join(lines)
    if height:
        body = (f'<div style="height:{height}px; display:flex; flex-direction:column; justify-content:flex-end; '
                f'overflow:hidden"><div>{body}</div></div>')
    st.html(f'<div class="term">{body}</div>')


def prompt(user_host, cwd="~"):
    return f'<span class="g">{e(user_host)}</span>:<span class="b">{cwd}</span>$ '


def tmux_bar(session, windows, color, host):
    now = datetime.now().strftime("%H:%M %d-%b-%y")
    left = f"[{session}] " + " ".join(f"{i}:{w}{'*' if i == 0 else '-' if i == 1 else ''}" for i, w in enumerate(windows))
    st.html(f'<div class="tmux" style="background:{color}">{e(left)}'
            f'<span style="float:right">"{e(host)}" {now}</span></div>')


def shell_lines(target, user_host, local_key, motd):
    """Admin shell pane: what was typed, as sent on the control bus, and the daemon's reply once applied."""
    items = [(c["t"], "cmd", c) for c in C.commands(target, 14)]
    items += [(t, "local", (line, out)) for t, line, out in st.session_state.get(local_key, [])[-14:]]
    items.sort(key=lambda x: x[0])
    lines = list(motd)
    for _, kind, x in items[-12:]:
        if kind == "cmd":
            typed = x["args"].get("_typed") or f'{x["cmd"]} {args_text(x["args"])}'
            lines.append(prompt(user_host) + e(typed))
            lines.append(f'{e(target)}d: {e(x["reply"] or "")}' if x["status"] != "sent" else
                         span(f"{target}d: request sent, waiting for ack ...", "d"))
        else:
            line, out = x
            lines.append(prompt(user_host) + e(line))
            lines += [e(o) for o in out]
    lines.append(prompt(user_host))
    return lines


def run_shell(key, target, parse, local_key, helptext):
    """on_change callback of a shell prompt: parse the line, send the command(s), clear the prompt."""
    line = (st.session_state.get(key) or "").strip()
    st.session_state[key] = ""
    # The auto-refreshing panes on the page can re-submit the prompt's old value before the browser has
    # seen it cleared, which would fire this callback again: ignore the same line within 2 seconds.
    last = st.session_state.get(key + "_last")
    if not line or (last and last[0] == line and time.time() - last[1] < 2):
        return
    st.session_state[key + "_last"] = (line, time.time())
    out = parse(line)
    log = st.session_state.setdefault(local_key, [])
    if out is None:
        log.append((time.time(), line, helptext))
    elif out is False:
        log.append((time.time(), line, [f"-bash: {line.split()[0]}: invalid arguments - try 'help'"]))
    else:
        cmd, args = out
        send(target, cmd, _typed=line, **args)


FEED_HELP = ["usage: feedctl <command>",
             "  pause | resume       stop / restart publishing",
             "  speed <x>            replay speed, 0.25 .. 10",
             "  rewind               back to the start of the capture",
             "  gap <bp>             BTC price gap; alts follow beta x gap after their lag",
             "  clear                remove injected price adjustments"]


def parse_feed(line):
    w = line.split()
    if w and w[0] == "feedctl":
        w = w[1:]
    if not w or w[0] in ("help", "-h", "--help"):
        return None
    c = w[0]
    try:
        if c in ("pause", "resume"):
            return c, {}
        if c == "speed" and len(w) > 1:
            return "speed", {"x": max(0.25, min(10.0, float(w[1].rstrip("x"))))}
        if c in ("rewind", "restart"):
            return "restart", {}
        if c in ("gap", "shock") and len(w) > 1:
            return "shock", {"bp": max(-200.0, min(200.0, float(w[1].replace("bp", ""))))}
        if c == "clear":
            return "clear_shocks", {}
    except ValueError:
        pass
    return False


@st.fragment(run_every=1.0)
def feed_daemon():
    feed, *_ = C.stats()
    f = feed or {}
    if not C.status().get("FEED") or not feed:
        return term([span("feedd: no status on STAT.FEED - is the process running?  (python run.py)", "r")])
    L = [f'{span("feedd[%s]" % f.get("pid", "?"), "w")}: market data replay publisher, '
         f'bound tcp://{HOST}:{config.FEED_PORT}', ""]
    state = span("PAUSED ", "y") if f["paused"] else span("RUNNING", "g")
    L.append(f" state   {state}   speed {f['speed']:>5.2f}x   loop {f['loop']}   capture data/quotes.csv + trades.csv")
    n = 40
    k = int(f["progress"] * n)
    L.append(f" replay  clock {ts(f['data_ts'] * 1e9)}   rec {f['row']:>9,}/{f['rows']:,}  "
             f"[{span('#' * k, 'g')}{'.' * (n - k)}] {f['progress'] * 100:5.1f}%")
    L.append(f" output  seq {f['seq']:>10,}   rate {f['rate']:>6,.0f} msg/s   topics Q.<sym> T.<sym> STAT.FEED")
    off = f.get("offset_bp") or {}
    adj = "  ".join(f"{s[:3]} {span(f'{off.get(s, 0):+.2f}', 'y' if abs(off.get(s, 0)) > .005 else 'd')}" for s in SYMS)
    L.append(f" adjust  {adj}  bp   events injected {f['shocks']}")
    L.append("")
    L.append(span(" CHANNEL       QUOTES   TRADES        LAST MID     ADJ bp ", "inv"))
    for s in SYMS:
        q_, t_ = (f.get("counts") or {}).get(s, [0, 0])
        o = off.get(s, 0)
        L.append(f" {pad(s, 10)} {q_:>9,} {t_:>8,} {pad(px(s, (f.get('last_px') or {}).get(s)), 15, True)} "
                 f"{span(f'{o:>+10.2f}', 'y' if abs(o) > .005 else '')}")
    L.append("")
    L.append(span(f"-- pub.log {'-' * 86}", "d"))
    for m in reversed(f.get("tape") or []):
        s = m["s"]
        if m["k"] == "Q":
            body = f'b={span(pad(px(s, m["b"]), 11), "g")} a={span(pad(px(s, m["a"]), 11), "r")} {m["bs"]:.4f}x{m["as"]:.4f}'
        else:
            body = f'p={span(pad(px(s, m["p"]), 11), "w")} q={m["q"]:.4f}'
        L.append(f'{span(hms(m["tf"]), "d")} PUB seq={pad(m["seq"], 9)} {span(pad(m["k"] + "." + s, 10), "c")} {body}')
    term(L)


FEED_MOTD = [span("Linux colo-a 6.8.0-45-lowlatency #45 SMP PREEMPT_RT x86_64", "d"), "",
             prompt("ops@colo-a") + "feedctl help"] + [e(h) for h in FEED_HELP] + [""]


@st.fragment(run_every=1.0)
def feed_shell():
    term(shell_lines("feed", "ops@colo-a", "feed_local", FEED_MOTD), 560)


@st.fragment
def feed_prompt():
    st.text_input("cmd", key="feed_cmd", label_visibility="collapsed", placeholder="feedctl speed 2      (enter runs it)",
                  on_change=run_shell, args=("feed_cmd", "feed", parse_feed, "feed_local", FEED_HELP))


@st.fragment(run_every=5.0)
def feed_bar():
    tmux_bar("feed", ["feedd", "ops", "htop"], "#16a34a", "colo-a")


def feed():
    skins.use("term")
    left, right = st.columns([1.55, 1])
    with left:
        feed_daemon()
    with right:
        feed_shell()
        feed_prompt()
    feed_bar()


# ---------------------------------------------------------------------------- relay
RELAY_HELP = ["link shaping on wan0 (netem):",
              "  tc qdisc change dev wan0 root netem delay 80ms 5ms loss 1%",
              "  ip link set wan0 down [secs]     link down (default 5 s), comes back by itself",
              "  relayctl flush                   drop everything queued on the link"]


def parse_relay(line):
    if line.split()[-1] in ("help", "README") or line.startswith("cat"):
        return None
    if "flush" in line:
        return "flush", {}
    m = re.search(r"\bdown\b(?:\s+(\d+(?:\.\d+)?))?", line)
    if m and ("link" in line or "ifdown" in line):
        return "outage", {"s": max(1.0, min(30.0, float(m.group(1) or 5)))}
    if "netem" in line or "delay" in line or "loss" in line:
        _, r, *_ = C.stats()
        r = r or {}
        d = re.search(r"delay\s+(\d+(?:\.\d+)?)\s*(?:ms)?(?:\s+(\d+(?:\.\d+)?)\s*(?:ms)?)?", line)
        lo = re.search(r"loss\s+(\d+(?:\.\d+)?)\s*%?", line)
        if not d and not lo:
            return False
        delay = float(d.group(1)) if d else r.get("delay_ms", config.RELAY_DELAY_MS)
        jit = (float(d.group(2)) if d.group(2) else 0.0) if d else r.get("jitter_ms", config.RELAY_JITTER_MS)
        drop = float(lo.group(1)) / 100 if lo else (0.0 if d else r.get("drop", config.RELAY_DROP))
        return "link", {"delay_ms": min(1000.0, delay), "jitter_ms": min(500.0, jit), "drop": min(0.5, drop)}
    return False


@st.fragment(run_every=1.0)
def relay_watch():
    _, relay, *_ = C.stats()
    r = relay or {}
    L = [f'{span("Every 1.0s: relay-status", "w")}{" " * 50}wan-b: {datetime.now().strftime("%a %b %d %H:%M:%S %Y")}', ""]
    if not C.status().get("RELAY") or not relay:
        return term(L + [span("relay-status: no STAT.RELAY from relayd - is the process running?", "r")])
    down = r.get("outage_s")
    L.append(f'$ {span("tc -s qdisc show dev wan0", "w")}')
    L.append(f'qdisc netem 8001: root refcnt 2 limit 10000 delay {r["delay_ms"]:g}ms  {r["jitter_ms"]:g}ms '
             f'loss {r["drop"] * 100:g}%')
    L.append(f' Sent {r["fwd"]:,} msgs (dropped {r["dropped"]:,}, overlimits 0 requeues 0)')
    L.append(f' backlog {r["queue"]}p    {r["outage_lost"]:,} lost while link was down')
    L.append("")
    L.append(f'$ {span("ip -s link show wan0", "w")}')
    flags = "<BROADCAST,MULTICAST>" if down else "<BROADCAST,MULTICAST,UP,LOWER_UP>"
    L.append(f'3: wan0: {e(flags)} mtu 1500 qdisc netem state ' +
             (span(f"DOWN  (back in {down}s)", "r") if down else span("UP", "g")))
    L.append(f'    from tcp://{config.FEED_HOST}:{config.FEED_PORT} (feedd@colo-a)   to tcp://{HOST}:{config.RELAY_PORT} '
             f'(client-1..3)')
    L.append(f'    RX msgs {r["received"]:>12,}   TX msgs {r["fwd"]:>12,}   dropped {r["dropped"]:>7,}   '
             f'{r["rate"]:>5,.0f} msg/s')
    L.append("")
    lat = C.latency(10)["relay"]
    held = r.get("held_ms") or [None, None]
    L.append(f'$ {span("relayd --stats", "w")}')
    L.append(f' hold on link    p50 {fmt(held[0], "{:7.2f}")} ms   p99 {fmt(held[1], "{:7.2f}")} ms')
    L.append(f' feed -> client  p50 {fmt(an.pctl(lat, 50), "{:7.2f}")} ms   p99 {fmt(an.pctl(lat, 99), "{:7.2f}")} ms'
             f'   n={len(lat):,} (10 s)')
    L.append(f' loss            {r["dropped"] / max(1, r["received"]):.3%}     ordering FIFO')
    L.append("")
    L.append(span(f"-- forwarded {'-' * 74}", "d"))
    for m in reversed(r.get("tape") or []):
        s = m["s"]
        val = f"{px(s, m['b'])}/{px(s, m['a'])}" if m["k"] == "Q" else f"{px(s, m['p'])} x {m['q']:.4f}"
        L.append(f'{span(hms(m["tr"]), "d")} FWD seq={pad(m["seq"], 9)} {span(pad(m["k"] + "." + s, 10), "c")} '
                 f'{pad(val, 24)} held {m["held_ms"]:6.1f}ms')
    lost = list(reversed(r.get("lost") or []))[:6]
    if lost:
        L.append(span(f"-- dropped {'-' * 76}", "d"))
        for q, s, why in lost:
            L.append(f'{span("DROP", "r")} seq={pad(q, 9)} {pad(s, 9)} {span(why, "r" if why == "outage" else "y")}')
    term(L)


RELAY_MOTD = [span("Linux wan-b 6.8.0-45-generic #45 SMP x86_64", "d"), "",
              prompt("netops@wan-b") + "cat README"] + [e(h) for h in RELAY_HELP] + [""]


@st.fragment(run_every=1.0)
def relay_shell():
    term(shell_lines("relay", "netops@wan-b", "relay_local", RELAY_MOTD), 560)


@st.fragment
def relay_prompt():
    st.text_input("cmd", key="relay_cmd", label_visibility="collapsed",
                  placeholder="tc qdisc change dev wan0 root netem delay 80ms 5ms loss 1%",
                  on_change=run_shell, args=("relay_cmd", "relay", parse_relay, "relay_local", RELAY_HELP))


@st.fragment(run_every=5.0)
def relay_bar():
    tmux_bar("wan", ["watch", "netops", "tcpdump"], "#2f6fb7", "wan-b")


def relay():
    skins.use("term")
    left, right = st.columns([1.55, 1])
    with left:
        relay_watch()
    with right:
        relay_shell()
        relay_prompt()
    relay_bar()


# ============================================================================ exchange desktop app
EX_TABS = ["Market Watch", "Sessions", "Order Log", "Time & Sales", "Risk Controls"]


def desk_chrome(title, menu):
    st.html(f'<div class="desk"><div class="win-title"><span>{e(title)}</span><span class="btns">_ ▫ ✕</span></div>'
            f'<div class="win-menu">{"".join(f"<span><u>{e(m[0])}</u>{e(m[1:])}</span>" for m in menu)}</div></div>')


def desk_pane(cap, body, height=None):
    h = f' style="height:{height}px"' if height else ""
    return f'<div class="desk-pane"><div class="desk-cap">{e(cap)}</div><div class="scroll"{h}>{body}</div></div>'


def status_bar(items):
    return '<div class="statusbar">' + "".join(f"<span>{e(i)}</span>" for i in items) + "</div>"


def ex_status(tel, ex):
    ags = tel.get("agents") or {}
    fees = ex.get("fees_bps") or ["-", "-"]
    return status_bar(["Market HALTED" if ex.get("halted") else "Market OPEN",
                       f"Sessions {sum(a['connected'] for a in ags.values())}/{len(ags)}",
                       f"In {ex.get('msgs_in', 0):,}", f"Out {ex.get('msgs_out', 0):,}", f"GW queue {ex.get('gw_queue', 0)}",
                       f"Resting {ex.get('resting', 0)}", f"Pos limit ${ex.get('max_pos', 0):,.0f}",
                       f"Taker {fees[0]} bp / maker -{fees[1]} bp", f"pid {ex.get('pid', '-')}",
                       datetime.now().strftime("%H:%M:%S")])


def depth_rows(sym, x):
    """Depth ladder: resting orders in our book plus the liquidity provider's top of book (LP)."""
    asks = sorted([(p_, q_, n) for p_, q_, n in x["book"]["asks"]] + [(x["ask"], x["asz"], "LP")], key=lambda r: r[0])[:7]
    bids = sorted([(p_, q_, n) for p_, q_, n in x["book"]["bids"]] + [(x["bid"], x["bsz"], "LP")], key=lambda r: -r[0])[:7]
    rows = [["", "", "", (px(sym, p_), "num ask"), (f"{q_:.4f}", "num"), (str(n), "gr")] for p_, q_, n in asks[::-1]]
    rows += [{"cells": [(str(n), "gr"), (f"{q_:.4f}", "num"), (px(sym, p_), "num bid"), "", "", ""],
              "cls": "sel" if i == 0 else ""} for i, (p_, q_, n) in enumerate(bids)]
    return rows


def ex_market_watch(tel, ex, f):
    rows = []
    for s in SYMS:
        x = tel["symbols"][s]
        fs = f[f.s == s] if len(f) else f
        n_int = sum(n for *_, n in x["book"]["bids"]) + sum(n for *_, n in x["book"]["asks"])
        rows.append([(s, "bold"), ("HALT", "bad") if ex["halted"] else ("OPEN", "good"), (f"{x['bsz']:.4f}", "num"),
                     (px(s, x["bid"]), "num bid"), (px(s, x["ask"]), "num ask"), (f"{x['asz']:.4f}", "num"),
                     (px(s, x.get("last")), "num"), (fmt(x.get("spread_bps"), "{:.2f}"), "num"), (n_int, "num"),
                     (f"{len(fs):,}", "num"), (f"{fs.notional.sum() / 1e6 if len(fs) else 0:,.3f}", "num")])
    grid = rows_table(["Symbol", "Status", "Bid Size", "Bid", "Ask", "Ask Size", "Last", "Sprd bp", "Orders",
                       "Trades", "Value (M)"], rows, "grid", left=(0, 1))
    sym = st.radio("depth", SYMS, horizontal=True, key="ex_sym", label_visibility="collapsed")
    depth = rows_table(["Ord", "Bid Qty", "Bid", "Ask", "Ask Qty", "Ord"], depth_rows(sym, tel["symbols"][sym]), "grid")
    tr = f.tail(18).iloc[::-1] if len(f) else f
    trows = [[(hms(r.t, 3), "num l"), r.s, (px(r.s, r.px), "num bid" if r.agg_side == "B" else "num ask"),
              (f"{r.qty:.5f}", "num"), (f"{r.notional:,.0f}", "num"),
              (r.agg if r.agg_side == "B" else r.pas).upper(), (r.pas if r.agg_side == "B" else r.agg).upper()]
             for r in tr.itertuples()]
    trades = rows_table(["Time", "Symbol", "Price", "Qty", "Value", "Buyer", "Seller"], trows, "grid", left=(0, 1, 5, 6))
    st.html(f'<div class="desk" style="display:flex; gap:4px"><div style="flex:1.55">{desk_pane("Market Watch", grid)}'
            f'<div style="height:4px"></div>{desk_pane("Last Trades", trades, 330)}</div>'
            f'<div style="flex:1">{desk_pane(f"Depth - {sym}   (Ord = resting orders, LP = liquidity provider)", depth)}'
            f'</div></div>' + ex_status(tel, ex))


def ex_sessions(tel, ex):
    rows = []
    for n, a in sorted(tel["agents"].items(), key=lambda kv: (kv[1]["kind"], kv[0])):
        worst = max([abs(q) * tel["symbols"][s]["mid"] for s, q in (a.get("pos") or {}).items()] + [0])
        use = worst / ex["max_pos"] * 100
        st_ = ("KILLED", "bad") if a.get("killed") else ("LOGGED ON", "good") if a.get("connected") else ("LOGGED OFF", "bad")
        wl = (a.get("lat") or {}).get("ord_ms", [None, None])
        rows.append({"cells": [(n.upper(), "bold"), a["kind"].upper(), MACHINE.get(n, "?"), st_,
                               (f"{a['n_orders']:,}", "num"), (f"{a['n_cancels']:,}", "num"), (f"{a['n_fills']:,}", "num"),
                               (a["n_rejects"], "num" + (" bad" if a["n_rejects"] else "")), (a.get("open_orders", 0), "num"),
                               (f"{worst:,.0f}", "num"), (f"{use:.0f}%", "num" + (" bad" if use > 85 else " bk" if use > 60 else "")),
                               (fmt(wl[0], "{:.2f}"), "num"), (fmt(wl[1], "{:.2f}"), "num"),
                               (f"{a['pnl']:+,.2f}", "num " + ("pos" if a["pnl"] >= 0 else "neg"))],
                     "cls": "sel" if a.get("killed") else ""})
    grid = rows_table(["CompID", "Tier", "Host", "State", "Orders", "Cancels", "Fills", "Rejects", "Open", "Max Pos $",
                       "Limit Use", "Wire p50 ms", "Wire p99 ms", "P&L"], rows, "grid", left=(0, 1, 2, 3))
    st.html('<div class="desk">' + desk_pane("Gateway Sessions", grid) + ex_status(tel, ex) + "</div>")


def ex_order_log(tel, ex):
    pick = st.radio("filter", ["All except HFT_MM", "All"] + sorted(tel["agents"]), horizontal=True, key="ex_trace",
                    label_visibility="collapsed")
    keep = (lambda n: n != "hft_mm") if pick == "All except HFT_MM" else (lambda n: True) if pick == "All" \
        else (lambda n: n == pick)
    ev = []
    for t_ in ex.get("trace") or []:
        if not keep(t_["who"]):
            continue
        s, t0 = t_["s"], t_["t"]
        typ = "MKT" if t_["px"] is None else "LMT"
        ev.append((t0, 0, [(hms(t0), "num l"), ("New Order", "bold"), t_["who"].upper(), t_["cid"].split("-")[-1],
                           "Buy" if t_["side"] == "B" else "Sell", (f"{t_['qty']:.5g}", "num"), s,
                           (px(s, t_["px"]) if t_["px"] else "", "num"), f"{typ} {t_.get('tif') or ''}",
                           f"wire {fmt(t_.get('wire_ms'), '{:.2f}')} ms"]))
        for i, (p_, q_, c) in enumerate(t_["steps"]):
            ev.append((t0, 1 + i, ["", ("   Execution", "pos"), "", "", "", (f"{q_:.5g}", "num"), s,
                                   (px(s, p_), "num"), "", f"contra {c.upper()}"]))
        res = t_["res"]
        cl = "bad" if res.startswith("REJ") else "good" if res == "FILLED" else "bk" if "PARTIAL" in res else ""
        ev.append((t0, 99, ["", ("   Order State", ""), "", "", "", "", "", "", "", (res, cl)]))
    for t_, owner, s, side, p_, q_ in ex.get("sweeps") or []:
        if keep(owner):
            ev.append((t_, 0, [(hms(t_), "num l"), ("LP Sweep", "bk"), owner.upper(), "", "Buy" if side == "B" else "Sell",
                               (f"{q_:.5g}", "num"), s, (px(s, p_), "num"), "", "resting order hit by LP price move"]))
    ev.sort(key=lambda x: (-x[0], x[1]))
    grid = rows_table(["Time", "Event", "CompID", "ClOrdID", "Side", "Qty", "Symbol", "Price", "Type", "Info"],
                      [x[2] for x in ev[:80]], "grid", left=(0, 1, 2, 3, 4, 6, 8, 9))
    st.html('<div class="desk">' + desk_pane("Order Log (matching engine)", grid, 600) + ex_status(tel, ex) + "</div>")


def ex_time_sales(tel, ex, f):
    tr = f.tail(60).iloc[::-1] if len(f) else f
    trows = [[(hms(r.t), "num l"), r.s, (px(r.s, r.px), "num bid" if r.agg_side == "B" else "num ask"),
              (f"{r.qty:.6f}", "num"), (f"{r.notional:,.2f}", "num"), "Buy" if r.agg_side == "B" else "Sell",
              r.agg.upper(), r.pas.upper()] for r in tr.itertuples()]
    grid = rows_table(["Time", "Symbol", "Price", "Qty", "Value", "Aggressor", "Taker", "Maker"], trows, "grid",
                      left=(0, 1, 5, 6, 7))
    st.html('<div class="desk">' + desk_pane("Time & Sales (all prints)", grid, 620) + ex_status(tel, ex) + "</div>")


@st.fragment(run_every=1.0)
def exchange_live(tab):
    tel = C.latest_tel() or {}
    ex = tel.get("exchange") or {}
    if not tel or not ex:
        st.html('<div class="desk">' + desk_pane("Connection", f"<p style='padding:8px'>Not connected to the matching "
                f"engine (telemetry tcp :{config.TEL_PORT}). Is the exchange process running?</p>") + "</div>")
        return
    f = C.fills_df()
    if tab == "Market Watch":
        ex_market_watch(tel, ex, f)
    elif tab == "Sessions":
        ex_sessions(tel, ex)
    elif tab == "Order Log":
        ex_order_log(tel, ex)
    elif tab == "Time & Sales":
        ex_time_sales(tel, ex, f)
    else:
        rows = [[(datetime.fromtimestamp(c["t"]).strftime("%H:%M:%S"), "num l"), c["cmd"], args_text(c["args"]),
                 ("Applied", "good") if c["status"] == "applied" else (c["status"].title(), "bk"), c["reply"] or ""]
                for c in C.commands("exchange", 14)]
        st.html('<div class="desk">' + desk_pane("Audit Trail", rows_table(["Time", "Action", "Parameters", "Status",
                "Reply"], rows, "grid", left=(0, 1, 2, 3, 4)), 300) + ex_status(tel, ex) + "</div>")


@st.fragment
def exchange_risk_controls():
    st.html('<div class="grpcap">Position limit (per session, per symbol)</div>')
    c1, c2, _ = st.columns([1, 0.45, 3])
    lim = c1.number_input("Limit USD", 25_000, 1_000_000, int(config.MAX_POS_NOTIONAL), 25_000, key="x_lim")
    c2.html("<div style='height:22px'></div>")
    if c2.button("Apply", key="x_lim_go"):
        send("exchange", "risk", max_pos=float(lim))
    st.html('<div class="grpcap">Gateway latency (one-way, per tier)</div>')
    c1, c2, c3, _ = st.columns([1, 1, 0.45, 2])
    gh = c1.selectbox("HFT / colocated, ms", [0.05, 0.1, 0.5, 1.0, 5.0, 10.0], index=1, key="x_gwh")
    gr = c2.selectbox("Retail / remote, ms", [0.1, 1.0, 5.0, 10.0, 30.0, 60.0, 100.0], index=4, key="x_gwr")
    c3.html("<div style='height:22px'></div>")
    if c3.button("Apply", key="x_gw_go"):
        send("exchange", "gateway", tier="hft", ms=gh)
        send("exchange", "gateway", tier="retail", ms=gr)
    st.html('<div class="grpcap">Session kill switch</div>')
    names = sorted(((C.latest_tel() or {}).get("agents") or {}))
    c1, c2, c3, _ = st.columns([1, 0.45, 0.45, 2.55])
    who_ = c1.selectbox("CompID", names, key="x_kill_who") if names else None
    c2.html("<div style='height:22px'></div>")
    c3.html("<div style='height:22px'></div>")
    if who_ and c2.button("Kill", key="x_kill"):
        send("exchange", "kill", agent=who_)
    if who_ and c3.button("Release", key="x_unkill"):
        send("exchange", "unkill", agent=who_)


@st.fragment
def exchange_toolbar():
    # its own fragment: a click reruns these three buttons only, not the whole page
    b = st.columns([0.8, 0.6, 0.8, 6])
    if b[0].button("Halt Market", key="x_halt"):
        send("exchange", "halt")
    if b[1].button("Resume", key="x_resume"):
        send("exchange", "resume")
    if b[2].button("Mass Cancel", key="x_cxl"):
        send("exchange", "cancel_all")


def exchange():
    skins.use("desk")
    desk_chrome(f"MatchOps 4.2  -  MATCH01 [colo-a  {HOST}]  -  Market Operations",
                ["File", "View", "Market", "Sessions", "Risk", "Tools", "Help"])
    exchange_toolbar()
    tab = st.radio("tab", EX_TABS, horizontal=True, key="ex_tab", label_visibility="collapsed")
    if tab == "Risk Controls":
        st.html('<div class="desk" style="background:#f0f0f0; border:1px solid #a8a8a8; padding:2px 8px">'
                '<b>Risk Controls</b> - changes apply immediately to new orders</div>')
        exchange_risk_controls()
    exchange_live(tab)
