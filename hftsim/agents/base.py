"""Agent base class: everything a trading client needs except the strategy itself.

* Market data: HFT agents subscribe to the feed directly (colocated); retail agents subscribe via
  the relay (WAN hop), so they literally see the market later.
* Orders: a DEALER socket to the exchange ROUTER; the socket identity is the agent name.
* Bookkeeping: open orders and position are tracked from exec reports (the agent's own view,
  which for retail lags the exchange's view by the gateway latency).
* Latency stamps: every order carries `trig` (feed send time of the event that caused it),
  `rx` (when the agent received that event) and `tx` (when it sent the order), so the exchange
  can split tick-to-trade into market-data / think / order-path latency.

Subclasses override on_quote / on_trade / on_fill / on_timer, state() (a few headline numbers) and
detail() (strategy-specific internals for the engineering console), list their tunable parameters in
PARAMS, and clear strategy memory in reset() (called on flatten). Before sending an order a strategy
may set self.why (shown in the order journal) and call self.signal(text) to log a decision.

Engineering telemetry (all measured on the agent's own clock, sent in every heartbeat):
  journal   life of each recent order: why it was sent, stamps feed->rx->tx, first response
            round trip, fills, final state, slippage against the mid at decision time
  latency   percentiles (p50/p90/p99/p99.9/max) of feed->rx, rx->tx (decision), tick-to-trade
            (feed->tx), order round trip (tx -> first exec report), plus a t2t histogram
  counters  orders, fills, cancels, rejects, IOC misses, order rate, order-to-trade ratio

Operator controls (control bus, topic CTL.<agent name>):
  pause / resume            stop / restart the strategy (pause also cancels its resting orders);
                            market data keeps flowing so the client's screen stays live
  flatten                   cancel everything and close all positions with market orders
  cancel_all                cancel resting orders only
  order {s, side, notional, type, offset_bp}   manual order typed by the operator
  set {param, value}        change a strategy parameter live (only names listed in PARAMS)
"""
import bisect
import itertools
import uuid
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR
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
        # --- engineering telemetry
        self.why = ""                            # reason attached to the next order (set by the strategy)
        self.journal = {}                        # cid -> lifecycle record (insertion ordered, last JOURNAL_N)
        self.siglog = deque(maxlen=30)           # (t_ns, text) strategy decisions
        self.lat_s = {k: deque(maxlen=4000) for k in ("feed_rx_us", "decide_us", "t2t_us", "rtt_ms")}
        self.cnt = defaultdict(int)
        self.sent_t = deque(maxlen=20000)        # send time of every order, for the order rate
        self.ctl = control.Listener(self.ctx, self.name)
        self.session = uuid.uuid4().hex
        self.synced = False
        self.flattening = False
        self.next_close = 0.0
        self._login()

    def _login(self):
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
        step = Decimal(str(tick))
        ticks = Decimal(str(px)) / step
        return float(ticks.to_integral_value(rounding=ROUND_FLOOR if side == "B" else ROUND_CEILING) * step)

    def order(self, sym, side, qty, px=None, tif="GTC", position_limit=None):
        cid = f"{self.name}-{self.session}-{next(self._cid)}"
        self.open[cid] = dict(s=sym, side=side, px=px, qty=qty, status="pending")
        tx = wire.now_ns()
        sent = self._send({"t": "NEW", "cid": cid, "s": sym, "side": side, "px": px, "qty": round(qty, 8), "tif": tif,
                           "trig": self._trig, "rx": self._rx, "tx": tx, "position_limit": position_limit})
        if not sent:                 # exchange unreachable: the order never left, forget it
            del self.open[cid]
            return None
        self._journal_new(cid, sym, side, qty, px, tif, tx)
        return cid

    def signal(self, text):
        """Log a strategy decision (shown in the console's signal log)."""
        self.siglog.append((wire.now_ns(), text))

    def market(self, sym, side, qty):
        return self.order(sym, side, qty, None, "IOC")

    def cancel(self, cid):
        o = self.open.get(cid)
        if o and o["status"] != "cancelling":
            o["status"] = "cancelling"
            self._send({"t": "CXL", "cid": cid})
            self.cnt["cxl_sent"] += 1

    def cancel_all(self):
        self._send({"t": "CXLALL"})
        self.cnt["cxl_sent"] += sum(o["status"] != "cancelling" for o in self.open.values())
        for o in self.open.values():
            o["status"] = "cancelling"

    def open_orders(self, sym=None, side=None):
        return {c: o for c, o in self.open.items()
                if (sym is None or o["s"] == sym) and (side is None or o["side"] == side)}

    def flatten(self):
        self.flattening = True
        self.next_close = 0.0
        self.cancel_all()

    def reconcile_flatten(self, now):
        if self.open or now < self.next_close:
            return
        balances = [(s, q) for s, q in self.pos.items() if abs(q) >= 0.5e-8]
        if not balances:
            self.reset()
            self.flattening = False
            self.signal("flatten complete")
            return
        for sym, qty in balances:
            self.market(sym, "S" if qty > 0 else "B", abs(qty))
        self.next_close = now + 0.5

    # ------------------------------------------------------------------ strategy hooks
    def on_quote(self, sym, q): pass
    def on_trade(self, sym, t): pass
    def on_fill(self, r): pass
    def on_timer(self, now): pass
    def state(self): return {}
    def detail(self): return {}
    def reset(self): pass

    # ------------------------------------------------------------------ operator commands
    def on_cmd(self, c):
        cmd, a = c.get("cmd"), c.get("args") or {}
        applied = True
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
        elif cmd == "order" and self.synced and not self.flattening:
            applied, msg = self.manual_order(a)
        elif cmd == "set" and a.get("param") in self.PARAMS:
            k = a["param"]
            lo, hi, _ = self.PARAMS[k]
            old = getattr(self, k)
            v = type(old)(min(hi, max(lo, float(a.get("value", old)))))
            setattr(self, k, v)
            msg = f"{k}: {old:g} -> {v:g}"
        else:
            applied = False
            msg = f"ignored '{cmd}'"
        self.ctl.done(c, msg, applied=applied)
        self.signal(f"operator: {cmd} -> {msg}")

    def manual_order(self, a):
        sym, side = a.get("s"), a.get("side")
        mid = self.mid(sym)
        if mid is None or side not in ("B", "S"):
            return False, "no market data or invalid side"
        qty = float(a.get("notional", 10_000)) / mid
        self.manual += 1
        self.why = "manual (operator)"
        if a.get("type") == "LMT":
            off = float(a.get("offset_bp", 0)) * 1e-4      # + = further from the market (passive)
            px = self.round_px(sym, mid * (1 - off) if side == "B" else mid * (1 + off), side)
            self.order(sym, side, qty, px)
            return True, f"{'BUY' if side == 'B' else 'SELL'} {qty:.6g} {sym} LMT {px:g}"
        self.market(sym, side, qty)
        return True, f"{'BUY' if side == 'B' else 'SELL'} {qty:.6g} {sym} MKT"

    # ------------------------------------------------------------------ engineering telemetry
    JOURNAL_N = 80

    def _journal_new(self, cid, sym, side, qty, px, tif, tx):
        self.cnt["orders"] += 1
        self.sent_t.append(tx)
        trig, rx = self._trig, self._rx
        if trig and rx:
            self.lat_s["feed_rx_us"].append((rx - trig) / 1e3)
            self.lat_s["decide_us"].append((tx - rx) / 1e3)
            self.lat_s["t2t_us"].append((tx - trig) / 1e3)
        self.journal[cid] = dict(cid=cid, s=sym, side=side, qty=qty, px=px, tif=tif, why=self.why,
                                 trig=trig, rx=rx, tx=tx, mid=self.mid(sym), first=None, done=None,
                                 filled=0.0, cost=0.0, n_fills=0, res="SENT")
        self.why = ""
        while len(self.journal) > self.JOURNAL_N:
            self.journal.pop(next(iter(self.journal)))

    def _journal_report(self, r, rx):
        j = self.journal.get(r.get("cid"))
        t = r.get("t")
        self.cnt[{"FILL": "fills", "ACK": "acks", "CXLD": "cxld", "REJ": "rejects"}.get(t, "other")] += 1
        if j is None:
            return
        if j["first"] is None:
            j["first"] = rx
            self.lat_s["rtt_ms"].append((rx - j["tx"]) / 1e6)
        if t == "FILL":
            j["n_fills"] += 1
            j["filled"] += r["qty"]
            j["cost"] += r["qty"] * r["px"]
            j["liq"] = r.get("liq")
            j["res"] = "FILLED" if r["leaves"] <= 1e-12 else "PARTIAL"
        elif t == "ACK":
            j["res"] = "LIVE"
        elif t == "CXLD":
            if j["tif"] == "IOC" or j["px"] is None:
                j["res"] = "IOC PART" if j["filled"] else "IOC MISS"
                self.cnt["ioc_miss"] += not j["filled"]
            else:
                j["res"] = "CXLD" + (" (part)" if j["filled"] else "")
        elif t == "REJ":
            j["res"] = "REJ " + r.get("reason", "")
        if j["res"] not in ("LIVE", "PARTIAL"):
            j["done"] = rx

    @staticmethod
    def _pctls(v):
        if not v:
            return None
        v = sorted(v)
        n = len(v)
        return [n] + [round(v[min(n - 1, int(q * n))], 3) for q in (.5, .9, .99, .999)] + [round(v[-1], 3)]

    # t2t histogram buckets, microseconds (log spaced)
    HIST_EDGES = [10, 20, 50, 100, 200, 500, 1000, 2000, 5000, 10000, 20000, 50000, 100000]

    def engineering(self, now):
        hist = [0] * (len(self.HIST_EDGES) + 1)
        for v in self.lat_s["t2t_us"]:
            hist[bisect.bisect_right(self.HIST_EDGES, v)] += 1
        st = self.sent_t
        r1 = len(st) - bisect.bisect_left(st, now - 1_000_000_000)
        r10 = (len(st) - bisect.bisect_left(st, now - 10_000_000_000)) / 10
        jr = []
        for j in list(self.journal.values())[-30:]:
            avg = j["cost"] / j["filled"] if j["filled"] else None
            slip = None
            if avg and j["mid"]:
                slip = round((avg / j["mid"] - 1) * 1e4 * (1 if j["side"] == "B" else -1), 2)
            us = lambda a, b: round((a - b) / 1e3, 1) if a and b else None
            jr.append([j["cid"].split("-")[-1], j["s"], j["side"], round(j["qty"], 8), j["px"], j["tif"], j["why"],
                       j["tx"], us(j["rx"], j["trig"]), us(j["tx"], j["rx"]),
                       round((j["first"] - j["tx"]) / 1e6, 3) if j["first"] else None,
                       j["res"], round(avg, 6) if avg else None, round(j["filled"], 8), slip, j.get("liq")])
        return {"lat": {k: self._pctls(v) for k, v in self.lat_s.items()},
                "hist": [self.HIST_EDGES, hist], "cnt": dict(self.cnt), "rate": [r1, round(r10, 1)],
                "journal": jr, "siglog": list(self.siglog)[-20:], "detail": self.detail()}

    # ------------------------------------------------------------------ plumbing
    def _send(self, msg):
        """Never blocks. While the exchange is unreachable, messages queue in ZeroMQ up to the
        high-water mark; past that, they are dropped here (and counted) instead of freezing the agent,
        which has to keep reading market data. Returns False if the message was dropped."""
        try:
            self.oe.send(wire.dumps({**msg, "session": self.session}), zmq.NOBLOCK)
            return True
        except zmq.Again:
            self.cnt["send_dropped"] += 1
            return False

    def _on_md(self, topic, m):
        if self._last_seq and m["seq"] > self._last_seq + 1:
            self.md_gaps += m["seq"] - self._last_seq - 1
        # each link delivers in order, so a lower seq means the feed restarted: follow it from there
        self._last_seq = m["seq"]
        rx = wire.now_ns()
        self._trig, self._rx = m["tf"], rx
        sym = m["s"]
        if m["k"] == "Q":
            m["mid"] = (m["b"] + m["a"]) / 2
            m["rx"] = rx
            self.quotes[sym] = m
            self.hist[sym].append((rx / 1e9, m["mid"]))
            if self.synced and not self.paused and not self.flattening:
                self.on_quote(sym, m)
        elif sym in self.quotes and self.synced and not self.paused and not self.flattening:
            self.on_trade(sym, m)

    def _on_report(self, r):
        cid, t = r.get("cid"), r.get("t")
        if t == "LOGIN_REQUIRED":
            # the exchange doesn't know this session (it restarted, or we did): log in again. Nothing
            # trades while unsynced; `paused` is left alone, it belongs to the operator.
            self.synced = False
            self._login()
            return
        if t == "SYNC":
            if r.get("session") == self.session and not self.synced:
                # the exchange's books are the truth: take its positions and resting orders
                self.reset()
                self.pos = defaultdict(float, r["pos"])
                self.open = {cid: {**o, "status": "live"} for cid, o in r["open"].items()}
                self.synced = True
                self.signal(f"session synced: {len(self.open)} open orders, "
                            f"{sum(abs(q) > 1e-9 for q in self.pos.values())} positions")
                if self.open or any(abs(q) > 1e-9 for q in self.pos.values()):
                    # inherited state the strategy didn't build (e.g. we crashed and restarted):
                    # get back to flat, then trade normally again (see reconcile_flatten)
                    self.flatten()
            return
        if not self.synced:
            return
        rx = wire.now_ns()
        self.reports.append({**r, "rx": rx})
        self._journal_report(r, rx)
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
            if self.synced and self.flattening:
                self.reconcile_flatten(now)
            if now >= next_timer:
                next_timer = now + self.timer_s
                # timer-driven orders are triggered by the latest market data we have seen
                if self.synced and not self.paused and not self.flattening:
                    self.on_timer(now)
            if now >= next_hb:
                next_hb = now + 0.5
                if self.synced:
                    self._send(self.heartbeat())
                else:
                    self._login()

    def heartbeat(self):
        """Everything the operator console shows about this client, from the client's own point of view."""
        st = {k: (round(v, 4) if isinstance(v, float) else v) for k, v in self.state().items()}
        st["md_gaps"] = self.md_gaps
        now = wire.now_ns()
        view = {s: [q["b"], q["a"], round((now - q["rx"]) / 1e6, 1), round((q["rx"] - q["tf"]) / 1e6, 3)]
                for s, q in self.quotes.items()}
        orders = [[c, o["s"], o["side"], o["px"], round(o["qty"], 8), o["status"]] for c, o in self.open.items()][:20]
        ctl = {"flattening": self.flattening, "paused": self.paused, "manual": self.manual, "ack": self.ctl.ack, "pid": os.getpid(),
               "params": {k: [getattr(self, k), lo, hi, label] for k, (lo, hi, label) in self.PARAMS.items()}}
        return {"t": "HB", "state": st, "view": view, "orders": orders, "reports": list(self.reports), "ctl": ctl,
                "hb_t": now, "eng": self.engineering(now)}
