"""Health check: is market data really flowing through every hop, and is every node alive and trading?

Run it on any machine that can reach the nodes (same HFT_*_HOST settings as the nodes themselves):

    python -m hftsim.health                # one 20 s check, prints a report, exit code 0 = all OK
    python -m hftsim.health --watch        # keep checking every 20 s
    python -m hftsim.health --window 60    # longer window (slow agents only trade every few seconds)

It listens, it never sends anything:
  feed      SUB feed :5555      ticks per second, sequence gaps, feed status
  relay     SUB relay :5556     ticks per second after the WAN hop, latency feed -> here, losses
  exchange  SUB tel :5558       telemetry arriving, market open, messages in
  agents    (inside telemetry)  connected, running (not paused / killed), market data fresh on the
                                agent's own side, orders and fills actually happening in the window
"""
import argparse
import sys
import time

import zmq

from hftsim import config, wire
from hftsim.agents.__main__ import REGISTRY

STALE_MD_MS = 3000          # an agent whose newest quote is older than this is not getting data


class Stream:
    def __init__(self):
        self.n = 0
        self.lat = []
        self.gaps = 0
        self.last_seq = None
        self.stat = None
        self.last_rx = 0.0

    def tick(self, m, rx):
        self.n += 1
        self.last_rx = time.time()
        self.lat.append((rx - m["tf"]) / 1e6)
        if self.last_seq is not None and m["seq"] > self.last_seq + 1:
            self.gaps += m["seq"] - self.last_seq - 1
        self.last_seq = m["seq"]          # in-order link: lower seq = the feed restarted


def collect(window, nodes):
    ctx = zmq.Context.instance()
    addrs = {"feed": (config.feed_addr(), ("Q.", "T.", "STAT.FEED")),
             "relay": (config.relay_addr(), ("Q.", "T.", "STAT.RELAY")), "tel": (config.tel_addr(), ("TEL",))}
    socks = {wire.sub_socket(ctx, *addrs[n]): n for n in [*nodes, "tel"] if n != "exchange"}
    poller = zmq.Poller()
    for s in socks:
        s.setsockopt(zmq.LINGER, 0)
        poller.register(s, zmq.POLLIN)
    st = {"feed": Stream(), "relay": Stream()}
    tel_first = tel_last = None
    n_tel = 0
    t_end = time.time() + window
    while time.time() < t_end:
        for s, _ in poller.poll(100):
            while True:
                try:
                    topic, m = wire.recv_pub(s, zmq.NOBLOCK)
                except zmq.Again:
                    break
                rx = wire.now_ns()
                name = socks[s]
                if name == "tel":
                    n_tel += 1
                    tel_last = m
                    tel_first = tel_first or m
                elif topic.startswith("STAT"):
                    st[name].stat = m
                else:
                    st[name].tick(m, rx)
    for s in socks:
        s.close()
    return st, tel_first, tel_last, n_tel


def pctl(v, q):
    return wire.pctl(v, q) if v else None


def check(window, nodes=("feed", "relay", "exchange"), expect=None):
    """Returns (ok, lines). nodes: which hops to check; expect: agents that must be there (default all)."""
    st, t0, t1, n_tel = collect(window, nodes)
    rows, ok = [], True

    def row(node, good, text):
        nonlocal ok
        ok &= good
        rows.append(f"  {'OK  ' if good else 'FAIL'}  {node:<13} {text}")

    for name, label in (("feed", "feed"), ("relay", "relay")):
        if name not in nodes:
            continue
        s = st[name]
        rate = s.n / window
        p50, p99 = pctl(s.lat, .5), pctl(s.lat, .99)
        lat = f"latency p50 {p50:.2f} ms p99 {p99:.2f} ms" if s.n else "no ticks"
        paused = bool(s.stat and s.stat.get("paused"))
        good = s.n > 0 and not paused
        why = "" if good else ("  <- paused" if paused else "  <- nothing arriving")
        row(label, good, f"{rate:7.1f} ticks/s  seq {s.last_seq}  gaps {s.gaps}  {lat}{why}")

    if t1 is None:
        row("exchange", False, "no telemetry  <- exchange down or unreachable")
        return False, rows
    ex = t1["exchange"]
    d_in = ex["msgs_in"] - t0["exchange"]["msgs_in"]
    good = not ex["halted"] and n_tel > 0
    row("exchange", good, f"{n_tel / window:.1f} snapshots/s  {d_in / window:.1f} msgs in/s  resting {ex['resting']}"
                          f"  feed seq {t1['feed']['last_seq']}{'  <- HALTED' if ex['halted'] else ''}")

    now = t1["t"]
    expected = set(REGISTRY if expect is None else expect)
    for name, a in sorted(t1["agents"].items()):
        if name not in expected:
            continue
        a0 = t0["agents"].get(name, a)
        d_orders, d_fills = a["n_orders"] - a0["n_orders"], a["n_fills"] - a0["n_fills"]
        ctl = a.get("ctl") or {}
        view = a.get("view") or {}
        # view[sym] = [bid, ask, age ms at heartbeat time, feed->agent latency ms]; add heartbeat age
        hb_age = (now - (a.get("hb_t") or now)) / 1e6
        ages = [v[2] + hb_age for v in view.values()]
        worst = max(ages) if ages else None
        problems = []
        if not a["connected"]:
            problems.append("not connected")
        if a.get("killed"):
            problems.append("kill switch on")
        if ctl.get("paused"):
            problems.append("paused")
        if worst is None or worst > STALE_MD_MS:
            problems.append("market data stale" if worst else "no market data")
        if d_orders == 0 and not problems:
            problems.append(f"no orders in {window:g} s")
        md = f"md age {worst:.0f} ms" if worst is not None else "md -"
        lat = [v[3] for v in view.values()]
        md_lat = f"md lat {max(lat):.1f} ms" if lat else ""
        row(name, not problems, f"orders +{d_orders:<5} fills +{d_fills:<5} {md:<14} {md_lat:<16}"
                                f"{'  <- ' + ', '.join(problems) if problems else ''}")
    for missing in sorted(expected - set(t1["agents"])):
        row(missing, False, "never logged in")
    return ok, rows


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--window", type=float, default=20.0, help="seconds to listen per check")
    ap.add_argument("--watch", action="store_true", help="repeat forever")
    ap.add_argument("--nodes", nargs="+", default=["feed", "relay", "exchange"], choices=["feed", "relay", "exchange"])
    ap.add_argument("--expect", nargs="+", choices=list(REGISTRY), help="agents that must be up (default: all)")
    a = ap.parse_args()
    while True:
        print(f"health check, {a.window:g} s window, {time.strftime('%H:%M:%S')}  "
              f"(feed {config.feed_addr()}  relay {config.relay_addr()}  exchange {config.tel_addr()})", flush=True)
        ok, rows = check(a.window, a.nodes, a.expect)
        print("\n".join(rows))
        print("ALL OK" if ok else "PROBLEMS FOUND", flush=True)
        if not a.watch:
            sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
