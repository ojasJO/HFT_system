"""Background ZMQ collector for the terminal.

One daemon thread subscribes to the exchange (TEL snapshots + FILL prints), the feed (colocated path)
and the relay (remote path), and keeps bounded histories. Streamlit reruns read copies through the
accessors, so the UI never blocks on the network. Also turns raw data into an ALERT feed
(BTC jumps, block trades, quote pulls, risk rejects, relay packet loss, ...).

It also owns the sending end of the control bus (see hftsim/control.py): `send(target, cmd, **args)`
publishes an operator command, and `commands()` lists what was sent with the node's acknowledgement.
"""
import json
import sys
import threading
import time
from collections import deque
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import pandas as pd
import streamlit as st
import zmq

from hftsim import config, wire

QUOTE_WINDOW_S = 300.0      # bid/ask history kept per symbol (charts, lead-lag)
JUMP_BPS, JUMP_WINDOW_S = 3.0, 0.3
BLOCK_USD = 75_000


class Collector:
    def __init__(self):
        self.lock = threading.Lock()
        self.t0 = time.time()
        self.tel = deque(maxlen=2400)                 # ~20 min of snapshots
        self.fills = deque(maxlen=5000)
        self.quotes = {}                              # sym -> deque[(t_ns, bid, ask)]
        self.session_open = {}                        # sym -> first mid seen
        self.events = deque(maxlen=300)               # (t_s, level, text); level: info/warn/alert/good
        self.stat = {"FEED": None, "RELAY": None}
        self.stat_hist = {"FEED": deque(maxlen=600), "RELAY": deque(maxlen=600)}
        self.lat_colo = deque(maxlen=6000)            # (recv_ns, ms) feed -> here
        self.lat_relay = deque(maxlen=6000)           # (recv_ns, ms) feed -> relay -> here
        self.gaps = 0
        self.last_seq = None
        self.last_rx = {"TEL": 0.0, "FEED": 0.0, "RELAY": 0.0}
        self._prev_agents = {}
        self._last_jump = 0.0
        self._last_event = {}
        # control bus: the console binds, every node connects (one-way, nodes ack via their status)
        self.ctl_lock = threading.Lock()
        self.ctl_log = deque(maxlen=50)               # [t_s, target, cmd, args, id]
        self.ctl_id = 0
        self.ctl_error = None
        self.ctl = zmq.Context.instance().socket(zmq.PUB)
        self.ctl.setsockopt(zmq.LINGER, 0)
        try:
            self.ctl.bind(config.bind(config.CTRL_PORT))
        except zmq.ZMQError as e:                     # e.g. a second console already owns the port
            self.ctl_error = f"control port {config.CTRL_PORT} unavailable: {e}"
        self.thread = threading.Thread(target=self._run, daemon=True, name="collector")
        self.thread.start()

    # ------------------------------------------------------------------ control bus
    def send(self, target, cmd, **args):
        """Publish one operator command to a node (target = feed / relay / exchange / agent name / ALL)."""
        if self.ctl_error:
            return False
        with self.ctl_lock:
            self.ctl_id += 1
            msg = {"id": self.ctl_id, "cmd": cmd, "args": args}
            self.ctl.send_multipart([f"CTL.{target}".encode(), json.dumps(msg).encode()])
            self.ctl_log.append([time.time(), target, cmd, args, self.ctl_id])
        return True

    def acks(self):
        """Last command each node says it applied: {target: {"id", "msg", "n"}}."""
        out = {}
        with self.lock:
            for k in ("FEED", "RELAY"):
                if self.stat[k]:
                    out[k.lower()] = self.stat[k].get("ack")
            tel = self.tel[-1] if self.tel else {}
        out["exchange"] = (tel.get("exchange") or {}).get("ack")
        for n, a in (tel.get("agents") or {}).items():
            out[n] = (a.get("ctl") or {}).get("ack")
        return out

    def commands(self, target=None, n=12):
        """Recent commands, newest first, each with the node's reply once it has applied it."""
        acks = self.acks()
        with self.ctl_lock:
            log = [c for c in self.ctl_log if target is None or c[1] == target][-n:][::-1]
        out = []
        for t, tgt, cmd, args, cid in log:
            ack = acks.get(tgt) or {}
            done = (ack.get("id") or 0) >= cid
            out.append(dict(t=t, target=tgt, cmd=cmd, args=args,
                            status="applied" if done else "sent",
                            reply=ack.get("msg") if ack.get("id") == cid else ""))
        return out

    # ------------------------------------------------------------------ thread
    def _run(self):
        ctx = zmq.Context.instance()
        socks = {}
        for name, addr, topics in (("TEL", config.tel_addr(), ("TEL", "FILL")),
                                   ("FEED", config.feed_addr(), ("Q.", "STAT")),
                                   ("RELAY", config.relay_addr(), ("Q.", "T.", "STAT"))):
            s = wire.sub_socket(ctx, addr, topics)
            s.setsockopt(zmq.LINGER, 0)
            socks[s] = name
        poller = zmq.Poller()
        for s in socks:
            poller.register(s, zmq.POLLIN)
        while True:
            for s, _ in poller.poll(200):
                while True:
                    try:
                        topic, body = s.recv_multipart(zmq.NOBLOCK)
                    except zmq.Again:
                        break
                    try:
                        self._handle(socks[s], topic.decode(), json.loads(body), wire.now_ns())
                    except Exception as e:      # never let one bad message kill the collector
                        print("collector:", e, file=sys.stderr)

    def _event(self, level, text, key=None, every=0.0):
        """Add an alert. Alerts with the same key are rate-limited to one per `every` seconds,
        so a chatty source (quote pulls, packet loss) can't flood the feed."""
        now = time.time()
        if key is not None:
            if now - self._last_event.get(key, 0.0) < every:
                return
            self._last_event[key] = now
        self.events.append((now, level, text))

    def _handle(self, src, topic, m, rx):
        with self.lock:
            self.last_rx[src] = rx / 1e9
            if topic == "TEL":
                self._diff_agents(m)
                self.tel.append(m)
            elif topic == "FILL":
                self.fills.append(m)
                if m["notional"] >= BLOCK_USD:
                    side = "BUY" if m["agg_side"] == "B" else "SELL"
                    self._event("info", f"exchange: block print {m['s']} {side} ${m['notional'] / 1e3:,.0f}k @ {m['px']:,.2f}"
                                        f" agg={m['agg']} pas={m['pas']}")
            elif topic.startswith("STAT"):
                # file by who produced it: the relay also forwards the feed's own STAT.FEED
                k = m.get("src", "").upper()
                if k not in self.stat or (k == "FEED" and src != "FEED"):
                    return
                self.stat[k] = m
                self.stat_hist[k].append((rx / 1e9, m))
            elif src == "FEED":
                self.lat_colo.append((rx, (rx - m["tf"]) / 1e6))
                self._on_quote(m)
            else:                                   # relay path
                self.lat_relay.append((rx, (rx - m["tf"]) / 1e6))
                # feed seq is global and the relay link is FIFO: a jump in seq = messages dropped
                if self.last_seq is not None and m["seq"] > self.last_seq + 1:
                    n = m["seq"] - self.last_seq - 1
                    self.gaps += n
                    self._event("warn", f"relay: seq gap, {n} msg lost (seq {self.last_seq + 1})", key="loss", every=5)
                self.last_seq = m["seq"]

    def _on_quote(self, m):
        sym, t = m["s"], m["tf"]
        d = self.quotes.setdefault(sym, deque())
        d.append((t, m["b"], m["a"]))
        while d and d[0][0] < t - QUOTE_WINDOW_S * 1e9:
            d.popleft()
        mid = (m["b"] + m["a"]) / 2
        self.session_open.setdefault(sym, mid)
        if sym == config.LEADER and time.time() - self._last_jump > 1.5:
            for t0, b0, a0 in reversed(d):
                if t - t0 >= JUMP_WINDOW_S * 1e9:
                    mv = (mid / ((b0 + a0) / 2) - 1) * 1e4
                    if abs(mv) >= JUMP_BPS:
                        self._last_jump = time.time()
                        self._event("alert", f"md: BTCUSDT {mv:+.1f}bp in {JUMP_WINDOW_S * 1e3:.0f}ms (move threshold {JUMP_BPS:g}bp)")
                    break

    def _diff_agents(self, tel):
        """Compare this snapshot's per-agent counters with the previous one -> events."""
        for n, a in (tel.get("agents") or {}).items():
            p = self._prev_agents.get(n)
            st, pst = a.get("state") or {}, (p or {}).get("state") or {}
            if p is None:
                self._event("good", f"gateway: session logon {n} tier={a.get('kind')}")
            else:
                if a.get("connected") != p.get("connected"):
                    self._event("warn" if not a.get("connected") else "good",
                                f"gateway: {n} {'heartbeat lost' if not a.get('connected') else 'heartbeat resumed'}")
                if a.get("n_rejects", 0) > p.get("n_rejects", 0):
                    self._event("warn", f"exchange: order reject {n} (total {a['n_rejects']})")
                if st.get("guard_trips", 0) > pst.get("guard_trips", 0):
                    self._event("info", f"{n}: guard trip #{st['guard_trips']}, alt quotes pulled", key=f"guard-{n}", every=10)
                if st.get("entries", 0) > pst.get("entries", 0) and a.get("kind") == "hft":
                    self._event("good", f"{n}: entry #{st['entries']} (avg capture {st.get('avg_capture_bps')}bp)")
                if st.get("open_pairs", 0) > pst.get("open_pairs", 0):
                    z = "  ".join(f"{k[2:]} z={v:+.2f}" for k, v in st.items() if k.startswith("z_") and v is not None)
                    self._event("info", f"{n}: pair opened {z}")
                if st.get("parents_done", 0) > pst.get("parents_done", 0):
                    self._event("info", f"{n}: parent complete, shortfall {st.get('last_parent_shortfall_bps')}bp")
        self._prev_agents = tel.get("agents") or {}

    # ------------------------------------------------------------------ accessors (return copies)
    def status(self):
        now = time.time()
        with self.lock:
            return {k: now - v < 3.0 for k, v in self.last_rx.items()}

    def latest_tel(self):
        with self.lock:
            return self.tel[-1] if self.tel else None

    def tel_history(self):
        with self.lock:
            return list(self.tel)

    def fills_df(self):
        with self.lock:
            return pd.DataFrame(list(self.fills))

    def quotes_df(self, sym):
        with self.lock:
            q = list(self.quotes.get(sym, ()))
        df = pd.DataFrame(q, columns=["t", "bid", "ask"])
        df["mid"] = (df.bid + df.ask) / 2
        df["t"] = pd.to_datetime(df.t, unit="ns")
        return df

    def mid_at(self, sym, t_ns):
        """True (feed) mid of sym at time t_ns, from the colocated quote history."""
        with self.lock:
            d = self.quotes.get(sym)
            if not d:
                return None
            best = None
            for t, b, a in reversed(d):          # newest first; history is short so a scan is fine
                if t <= t_ns:
                    return (b + a) / 2
                best = (b + a) / 2
            return best

    def session_opens(self):
        with self.lock:
            return dict(self.session_open)

    def events_list(self, n=40):
        with self.lock:
            return list(self.events)[-n:][::-1]

    def latency(self, window_s=60.0):
        cut = wire.now_ns() - int(window_s * 1e9)
        with self.lock:
            return {"colo": [v for t, v in self.lat_colo if t >= cut],
                    "relay": [v for t, v in self.lat_relay if t >= cut]}

    def stats(self):
        with self.lock:
            return self.stat["FEED"], self.stat["RELAY"], list(self.stat_hist["FEED"]), \
                list(self.stat_hist["RELAY"]), self.gaps


@st.cache_resource
def shared():
    """One collector per dashboard process, shared by every browser tab and every rerun."""
    return Collector()
