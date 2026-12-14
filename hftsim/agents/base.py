"""Agent base class: everything a trading client needs except the strategy itself.

* Market data: HFT agents subscribe to the feed directly (colocated); retail agents subscribe via
  the relay (WAN hop), so they literally see the market later.
* Orders: a DEALER socket to the exchange ROUTER; the socket identity is the agent name.
* Bookkeeping: open orders and position are tracked from exec reports (the agent's own view,
  which for retail lags the exchange's view by the gateway latency).
* Latency stamps: every order carries `trig` (feed send time of the event that caused it),
  `rx` (when the agent received that event) and `tx` (when it sent the order), so the exchange
  can split tick-to-trade into market-data / think / order-path latency.

Subclasses override on_quote / on_trade / on_fill / on_timer and state(), list their tunable
parameters in PARAMS, and clear strategy memory in reset() (called on flatten).

Operator controls (control bus, topic CTL.<agent name>):
  pause / resume            stop / restart the strategy (pause also cancels its resting orders);
                            market data keeps flowing so the client's screen stays live
  flatten                   cancel everything and close all positions with market orders
  cancel_all                cancel resting orders only
  order {s, side, notional, type, offset_bp}   manual order typed by the operator
  set {param, value}        change a strategy parameter live (only names listed in PARAMS)
"""
import itertools
import os
import time
from collections import defaultdict, deque

import zmq

from hftsim import config, control, wire


class Agent:
    name = "agent"
    kind = "retail"          # "hft" (colocated) or "retail" (remote)
    strategy = "base"
    desc = ""
    timer_s = 1.0            # how often on_timer runs
    PARAMS = {}              # attribute -> (min, max, label) the operator may change live

    def __init__(self):
        self.ctx = zmq.Context()
        md_addr = config.feed_addr() if self.kind == "hft" else config.relay_addr()
        self.md = wire.sub_socket(self.ctx, md_addr, ("Q.", "T."))
        self.oe = self.ctx.socket(zmq.DEALER)
        self.oe.setsockopt_string(zmq.IDENTITY, self.name)
        self.oe.connect(config.order_addr())
        self.quotes = {}                         # sym -> latest quote dict (+ "mid", "rx")
        self.hist = defaultdict(lambda: deque(maxlen=4000))   # sym -> (rx_s, mid)
        self.pos = defaultdict(float)
        self.open = {}                           # cid -> {s, side, px, qty, status}
        self.n_fills = 0
        self.md_gaps = 0
        self._last_seq = 0
        self._cid = itertools.count(1)
        self._trig = self._rx = None             # stamps of the event being handled right now
        self.paused = False
        self.manual = 0                          # orders typed by the operator
        self.reports = deque(maxlen=15)          # last exec reports, as this client received them
        self.ctl = control.Listener(self.ctx, self.name)
        self._send({"t": "LOGIN", "kind": self.kind, "strategy": self.strategy, "desc": self.desc})

    # ------------------------------------------------------------------ helpers for strategies
    def mid(self, sym):
        q = self.quotes.get(sym)
        return q["mid"] if q else None

    def move_bps(self, sym, window_s):
        """Mid change over the last window_s seconds (agent's own clock), in bps."""
        h = self.hist[sym]
        if len(h) < 2:
            return 0.0
        now_t, now_mid = h[-1]
        for t, m in reversed(h):
            if now_t - t >= window_s:
                return (now_mid / m - 1) * 1e4
        return (now_mid / h[0][1] - 1) * 1e4

    def round_px(self, sym, px, side):
        """Round to tick, away from the touch (bids down, asks up), so we never cross by rounding."""
        tick = config.SYMBOLS[sym]["tick"]
        n = px / tick
        n = int(n) if side == "B" else -int(-n)
        return round(n * tick, 8)

    def order(self, sym, side, qty, px=None, tif="GTC"):
        cid = f"{self.name}-{next(self._cid)}"
        self.open[cid] = dict(s=sym, side=side, px=px, qty=qty, status="pending")
        self._send({"t": "NEW", "cid": cid, "s": sym, "side": side, "px": px, "qty": round(qty, 8), "tif": tif,
                    "trig": self._trig, "rx": self._rx, "tx": wire.now_ns()})
        return cid

    def market(self, sym, side, qty):
        return self.order(sym, side, qty, None, "IOC")

    def cancel(self, cid):
        o = self.open.get(cid)
        if o and o["status"] != "cancelling":
            o["status"] = "cancelling"
            self._send({"t": "CXL", "cid": cid})

    def cancel_all(self):
        self._send({"t": "CXLALL"})
        for o in self.open.values():
            o["status"] = "cancelling"

    def open_orders(self, sym=None, side=None):
        return {c: o for c, o in self.open.items()
                if (sym is None or o["s"] == sym) and (side is None or o["side"] == side)}

    def flatten(self):
        self.cancel_all()
        for sym, q in self.pos.items():
            if abs(q) > 1e-12 and sym in self.quotes:
                self.market(sym, "S" if q > 0 else "B", abs(q))
        self.reset()

    # ------------------------------------------------------------------ strategy hooks
    def on_quote(self, sym, q): pass
    def on_trade(self, sym, t): pass
    def on_fill(self, r): pass
    def on_timer(self, now): pass
    def state(self): return {}
    def reset(self): pass

    # ------------------------------------------------------------------ operator commands
    def on_cmd(self, c):
        cmd, a = c.get("cmd"), c.get("args") or {}
        self._trig = self._rx = None             # operator orders are not triggered by a market event
        if cmd == "pause":
            self.paused = True
            self.cancel_all()
            msg = "strategy paused, orders cancelled"
        elif cmd == "resume":
            self.paused = False
            msg = "strategy running"
        elif cmd == "flatten":
            self.flatten()
            msg = "flattening: cancel all + close positions"
        elif cmd == "cancel_all":
            self.cancel_all()
            msg = "cancel all sent"
        elif cmd == "order":
            msg = self.manual_order(a)
        elif cmd == "set" and a.get("param") in self.PARAMS:
            k = a["param"]
            lo, hi, _ = self.PARAMS[k]
            old = getattr(self, k)
            v = type(old)(min(hi, max(lo, float(a.get("value", old)))))
            setattr(self, k, v)
            msg = f"{k}: {old:g} -> {v:g}"
        else:
            msg = f"ignored '{cmd}'"
        self.ctl.done(c, msg)

    def manual_order(self, a):
        sym, side = a.get("s"), a.get("side")
        mid = self.mid(sym)
        if mid is None or side not in ("B", "S"):
            return "no market data for that symbol yet"
        qty = float(a.get("notional", 10_000)) / mid
        self.manual += 1
        if a.get("type") == "LMT":
            off = float(a.get("offset_bp", 0)) * 1e-4      # + = further from the market (passive)
            px = self.round_px(sym, mid * (1 - off) if side == "B" else mid * (1 + off), side)
            self.order(sym, side, qty, px)
            return f"{'BUY' if side == 'B' else 'SELL'} {qty:.6g} {sym} LMT {px:g}"
        self.market(sym, side, qty)
        return f"{'BUY' if side == 'B' else 'SELL'} {qty:.6g} {sym} MKT"

    # ------------------------------------------------------------------ plumbing
    def _send(self, msg):
        self.oe.send(wire.dumps(msg))

    def _on_md(self, topic, m):
        if self._last_seq and m["seq"] > self._last_seq + 1:
            self.md_gaps += m["seq"] - self._last_seq - 1
        self._last_seq = max(self._last_seq, m["seq"])
        rx = wire.now_ns()
        self._trig, self._rx = m["tf"], rx
        sym = m["s"]
        if m["k"] == "Q":
            m["mid"] = (m["b"] + m["a"]) / 2
            m["rx"] = rx
            self.quotes[sym] = m
            self.hist[sym].append((rx / 1e9, m["mid"]))
            if not self.paused:
                self.on_quote(sym, m)
        elif sym in self.quotes and not self.paused:
            self.on_trade(sym, m)

    def _on_report(self, r):
        cid, t = r.get("cid"), r.get("t")
        self.reports.append({**r, "rx": wire.now_ns()})
        o = self.open.get(cid)
        if t == "FILL":
            self.n_fills += 1
            self.pos[r["s"]] += r["qty"] if r["side"] == "B" else -r["qty"]
            if o:
                o["qty"] = r["leaves"]
                if r["leaves"] <= 1e-12:
                    del self.open[cid]
            self.on_fill(r)
        elif t == "ACK" and o and o["status"] == "pending":
            o["status"] = "live"
        elif t in ("CXLD", "REJ"):
            self.open.pop(cid, None)
            if t == "REJ":
                print(f"[{self.name}] reject {cid}: {r.get('reason')}", flush=True)

    def run(self):
        print(f"[{self.name}] {self.kind}/{self.strategy} up", flush=True)
        poller = zmq.Poller()
        poller.register(self.md, zmq.POLLIN)
        poller.register(self.oe, zmq.POLLIN)
        next_timer = next_hb = time.time()
        while True:
            for sock, _ in poller.poll(20):
                while True:
                    try:
                        if sock is self.md:
                            self._on_md(*wire.recv_pub(sock, zmq.NOBLOCK))
                        else:
                            self._on_report(wire.json.loads(sock.recv(zmq.NOBLOCK)))
                    except zmq.Again:
                        break
            for c in self.ctl.poll():
                self.on_cmd(c)
            now = time.time()
            if now >= next_timer:
                next_timer = now + self.timer_s
                # timer-driven orders are triggered by the latest market data we have seen
                if not self.paused:
                    self.on_timer(now)
            if now >= next_hb:
                next_hb = now + 0.5
                self._send(self.heartbeat())

    def heartbeat(self):
        """Everything the operator console shows about this client, from the client's own point of view."""
        st = {k: (round(v, 4) if isinstance(v, float) else v) for k, v in self.state().items()}
        st["md_gaps"] = self.md_gaps
        now = wire.now_ns()
        view = {s: [q["b"], q["a"], round((now - q["rx"]) / 1e6, 1), round((q["rx"] - q["tf"]) / 1e6, 3)]
                for s, q in self.quotes.items()}
        orders = [[c, o["s"], o["side"], o["px"], round(o["qty"], 8), o["status"]] for c, o in self.open.items()][:20]
        ctl = {"paused": self.paused, "manual": self.manual, "ack": self.ctl.ack, "pid": os.getpid(),
               "params": {k: [getattr(self, k), lo, hi, label] for k, (lo, hi, label) in self.PARAMS.items()}}
        return {"t": "HB", "state": st, "view": view, "orders": orders, "reports": list(self.reports), "ctl": ctl,
                "hb_t": now}
