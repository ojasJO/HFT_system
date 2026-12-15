"""Exchange: order gateway + matching engine + clearing + telemetry.

* Gateway: ROUTER :5557. Each agent logs in with a tier (hft / retail); the gateway delays every
  inbound order and outbound report by that tier's one-way latency (colocation vs remote).
* Matching: per-symbol internal price-time book (hftsim/book.py: price levels of FIFO queues). External liquidity is the replayed feed BBO,
  consumed until the next quote. Resting orders are filled passively when the outside market
  trades/quotes through them (counterparty "EXT").
* Clearing: cash, positions, fees, PnL marked to feed mid, fill markouts (adverse selection).
* Telemetry: PUB :5558 -> TEL snapshot every 0.5 s and one FILL per print (see CONTEXT.md).

Operator controls (control bus, topic CTL.exchange):
  halt / resume                 stop accepting new orders (cancels still work), like a circuit breaker
  kill {agent} / unkill {agent} per-participant kill switch: cancel its orders and block new ones
  risk {max_pos}                change the per-symbol position limit (USD notional)
  gateway {tier, ms}            change the one-way order-link latency of a tier (hft / retail)
  cancel_all                    pull every resting order off the book
"""
import os
import heapq
import itertools
import math
import random
import time
from collections import defaultdict, deque

import zmq

from hftsim import config, control, wire
from hftsim.book import BookSide

SIGN = {"B": 1, "S": -1}
OPP = {"B": "S", "S": "B"}


class Acct:
    def __init__(self, name, kind="retail", strategy="?", desc=""):
        self.name, self.kind, self.strategy, self.desc = name, kind, strategy, desc
        self.cash = self.fees = self.volume = self.maker_vol = self.taker_vol = 0.0
        self.pos = defaultdict(float)
        self.avg_px = defaultdict(float)     # average entry price of the open position, per symbol
        self.n_orders = self.n_cancels = self.n_fills = self.n_rejects = 0
        self.lat = {k: deque(maxlen=2000) for k in ("md_ms", "think_ms", "ord_ms", "t2t_ms")}
        self.mo = {h: [0.0, 0.0] for h in config.MARKOUT_HORIZONS}  # pnl usd, notional
        self.session = None
        self.state, self.last_seen = {}, 0.0
        self.hb = {}              # the client's own view (quotes it sees, reports it got, its controls)


class Exchange:
    def __init__(self):
        self.ctx = zmq.Context()
        self.feed = wire.sub_socket(self.ctx, config.feed_addr(), ("Q.", "T."))
        self.router = self.ctx.socket(zmq.ROUTER)
        self.router.setsockopt(zmq.ROUTER_MANDATORY, 0)
        self.router.bind(config.bind(config.ORDER_PORT))
        self.tel = self.ctx.socket(zmq.PUB)
        self.tel.bind(config.bind(config.TEL_PORT))
        self.ctl = control.Listener(self.ctx, "exchange")
        self.ext = {s: dict(bid=0.0, ask=0.0, bsz=0.0, asz=0.0, mid=0.0, last=0.0) for s in config.SYMBOLS}
        self.book = {s: {"B": BookSide("B"), "S": BookSide("S")} for s in config.SYMBOLS}
        self.orders = {}                     # (owner, cid) -> resting order dict
        self.by_owner = defaultdict(dict)    # owner -> {cid: order}, so per-participant work skips everyone else
        # (owner, sym, side) -> [open qty resting, number of orders]: what the position limit has to reserve.
        # Kept up to date on rest / fill / remove instead of summed over the owner's orders on every new order.
        self.open_qty = defaultdict(lambda: [0.0, 0])
        self.accts = {}
        self.flow = defaultdict(lambda: [0.0, 0])
        self.gw = []              # gateway delay heap: (release, n, direction, ident, msg)
        self.link_last = {}       # (owner, direction) -> last release time, keeps each link FIFO
        self.mo_heap = []         # markouts due: (due, n, owner, sym, sign, px, qty, horizon)
        self.seq = itertools.count()
        self.feed_msgs = self.last_seq = self.gaps = 0
        self.t_start = time.time()
        self.halted = False
        self.killed = set()
        self.max_pos = config.MAX_POS_NOTIONAL
        self.gw_lat = {k: list(v) for k, v in config.GATEWAY_LATENCY_MS.items()}
        self.msgs_in = self.msgs_out = 0
        # life of each participant's last orders (arrival, each match step, result). One short history
        # per participant, so the market maker's flood of quotes can't push everyone else out.
        self.trace = defaultdict(lambda: deque(maxlen=12))
        self.sweeps = deque(maxlen=20)    # resting orders filled because the outside market traded through

    # ------------------------------------------------------------------ gateway
    def _enqueue(self, direction, owner, msg):
        """Delay a message by the owner's one-way link latency. Like TCP, one link never reorders:
        a message is never released before the previous one on the same (owner, direction)."""
        a = self.accts.get(owner)
        mean, jit = self.gw_lat[a.kind if a else "retail"]
        release = time.perf_counter() + max(0.02, random.gauss(mean, jit / 2)) / 1000
        release = max(release, self.link_last.get((owner, direction), 0.0))
        self.link_last[(owner, direction)] = release
        heapq.heappush(self.gw, (release, next(self.seq), direction, owner, msg))

    def send(self, owner, msg):
        self._enqueue("out", owner, msg)

    def on_wire(self, ident, msg):
        owner = ident.decode()
        if msg.get("t") == "LOGIN":
            a = self.accts.get(owner) or Acct(owner)
            session = msg.get("session")
            if session and session != a.session:
                # Retire in-flight messages from the old process before taking the snapshot.
                self.gw = [item for item in self.gw if item[3] != owner]
                heapq.heapify(self.gw)
                a.session = session
            a.kind, a.strategy, a.desc = msg.get("kind", "retail"), msg.get("strategy", "?"), msg.get("desc", "")
            a.last_seen = time.time()
            self.accts[owner] = a
            if session:
                self.send(owner, {"t": "SYNC", "session": session, "pos": dict(a.pos),
                                  "open": {cid: {k: o[k] for k in ("s", "side", "px", "qty")}
                                           for cid, o in self.by_owner[owner].items()}})
            print(f"[exch] login {owner} ({a.kind}/{a.strategy})", flush=True)
            return
        if owner not in self.accts:
            self.accts[owner] = Acct(owner)
        if msg.get("session") != self.accts[owner].session:
            self.send(owner, {"t": "LOGIN_REQUIRED"})
            return
        self.msgs_in += 1
        self._enqueue("in", owner, msg)

    def pump_gateway(self):
        now = time.perf_counter()
        while self.gw and self.gw[0][0] <= now:
            _, _, d, owner, msg = heapq.heappop(self.gw)
            if d == "out":
                self.msgs_out += 1
                self.router.send_multipart([owner.encode(), wire.dumps(msg)])
            else:
                self.handle(owner, msg)

    # ------------------------------------------------------------------ orders
    def handle(self, owner, m):
        a = self.accts[owner]
        a.last_seen = time.time()
        t = m.get("t")
        if t == "HB":
            a.state = m.get("state", {})
            a.hb = {k: m.get(k) for k in ("view", "reports", "ctl", "orders", "hb_t", "eng")}
        elif t == "NEW":
            self.new_order(a, m)
        elif t == "CXL":
            o = self.orders.get((owner, m.get("cid")))
            if o:
                self.remove(o)
                a.n_cancels += 1
                self.send(owner, {"t": "CXLD", "cid": o["cid"], "leaves": o["qty"]})
        elif t == "CXLALL":
            self.cancel_owner(owner)

    def cancel_owner(self, owner):
        a = self.accts[owner]
        for o in list(self.by_owner[owner].values()):
            self.remove(o)
            a.n_cancels += 1
            self.send(owner, {"t": "CXLD", "cid": o["cid"], "leaves": o["qty"]})

    def new_order(self, a, m):
        a.n_orders += 1
        sym, side, cid = m.get("s"), m.get("side"), m.get("cid")
        qty, px = float(m.get("qty") or 0), m.get("px")
        ext = self.ext.get(sym)
        now = wire.now_ns()
        tr = dict(t=now, who=a.name, cid=cid, s=sym, side=side, px=px, qty=qty, tif=m.get("tif"),
                  wire_ms=round((now - m["tx"]) / 1e6, 2) if m.get("tx") else None, steps=[], res="")
        self.trace[a.name].append(tr)
        if self.halted:
            return self.reject(a, cid, "market halted", tr)
        if a.name in self.killed:
            return self.reject(a, cid, "kill switch on", tr)
        if (ext is None or side not in SIGN or not math.isfinite(qty) or qty <= 0 or not ext["mid"]
                or (px is not None and (not isinstance(px, (int, float)) or not math.isfinite(px) or px <= 0))):
            return self.reject(a, cid, "bad order / no market", tr)
        reserved = self.open_qty[(a.name, sym, side)][0] if side in SIGN else 0.0
        projected = SIGN[side] * a.pos[sym] + reserved + qty
        local_limit = m.get("position_limit")
        if local_limit is not None and (not isinstance(local_limit, (int, float)) or not math.isfinite(local_limit)
                                        or local_limit <= 0):
            return self.reject(a, cid, "bad position limit", tr)
        limit = min(self.max_pos, local_limit) if local_limit is not None else self.max_pos
        if projected * ext["mid"] > limit + 1e-6:
            return self.reject(a, cid, "risk limit", tr)
        if (a.name, cid) in self.orders:
            return self.reject(a, cid, "duplicate cid", tr)
        trig, rx, tx = m.get("trig"), m.get("rx"), m.get("tx")
        if trig and rx and tx:
            a.lat["md_ms"].append((rx - trig) / 1e6)
            a.lat["think_ms"].append((tx - rx) / 1e6)
            a.lat["ord_ms"].append((now - tx) / 1e6)
            a.lat["t2t_ms"].append((now - trig) / 1e6)

        o = dict(owner=a.name, cid=cid, s=sym, side=side, px=px, qty=qty, tr=tr, position_limit=local_limit)
        self.match(o)
        filled = qty - o["qty"]
        if o["qty"] <= 1e-12:
            tr["res"] = "FILLED"
            return
        if px is None or m.get("tif") == "IOC":
            tr["res"] = ("PARTIAL, rest cancelled (IOC)" if filled > 1e-12 else "NO FILL, cancelled (IOC)")
            self.send(a.name, {"t": "CXLD", "cid": cid, "leaves": o["qty"]})
        else:
            self.rest(o)
            tr["res"] = ("PARTIAL, rest on book" if filled > 1e-12 else "RESTING on book")
            self.send(a.name, {"t": "ACK", "cid": cid, "leaves": o["qty"], "px": px})

    def reject(self, a, cid, reason, tr=None):
        a.n_rejects += 1
        if tr is not None:
            tr["res"] = f"REJECTED: {reason}"
        self.send(a.name, {"t": "REJ", "cid": cid, "reason": reason})

    def best_contra(self, sym, side, owner):
        for o in self.book[sym][OPP[side]]:
            if o["owner"] != owner:  # self-trade prevention: skip own orders
                return o
        return None

    def match(self, o):
        sym, side, ext = o["s"], o["side"], self.ext[o["s"]]
        sgn = SIGN[side]
        while o["qty"] > 1e-12:
            inside = self.best_contra(sym, side, o["owner"])
            ext_px = ext["ask"] if side == "B" else ext["bid"]
            ext_sz = ext["asz"] if side == "B" else ext["bsz"]
            use_ext = ext_sz > 1e-12 and ext_px > 0 and (inside is None or sgn * (inside["px"] - ext_px) > 0)
            px = ext_px if use_ext else (inside["px"] if inside else None)
            if px is None or (o["px"] is not None and sgn * (px - o["px"]) > 0):
                break
            q = min(o["qty"], ext_sz if use_ext else inside["qty"])
            if "tr" in o:     # record each step of the match for the order trace on the console
                o["tr"]["steps"].append([px, round(q, 8), "EXT" if use_ext else inside["owner"]])
            if use_ext:
                ext["asz" if side == "B" else "bsz"] -= q   # outside size is used up until the next quote
                self.fill(o, px, q, "T", "EXT")
            else:
                self.fill(o, px, q, "T", inside["owner"])
                self.fill(inside, px, q, "M", o["owner"])
                if inside["qty"] <= 1e-12:
                    self.remove(inside)

    def fill(self, o, px, qty, liq, contra):
        """Book one side of a trade for order o: reduce its open qty, update the owner's cash/position/fees,
        schedule markouts, send the exec report, and publish the print (once per trade, from the aggressor)."""
        o["qty"] -= qty
        if o.get("_on_book"):
            self.open_qty[(o["owner"], o["s"], o["side"])][0] -= qty
        a = self.accts[o["owner"]]
        sgn, notional = SIGN[o["side"]], px * qty
        a.cash -= sgn * notional
        self.update_avg(a, o["s"], sgn * qty, px)
        a.pos[o["s"]] += sgn * qty
        a.volume += notional
        a.n_fills += 1
        if liq == "T":
            a.fees += notional * config.TAKER_FEE_BPS * 1e-4
            a.taker_vol += notional
        else:
            a.fees -= notional * config.MAKER_REBATE_BPS * 1e-4
            a.maker_vol += notional
        now = time.perf_counter()
        for h, dt in config.MARKOUT_HORIZONS.items():
            heapq.heappush(self.mo_heap, (now + dt, next(self.seq), a.name, o["s"], sgn, px, qty, h))
        self.send(a.name, {"t": "FILL", "cid": o["cid"], "s": o["s"], "side": o["side"], "px": px, "qty": qty,
                           "leaves": max(0.0, o["qty"]), "liq": liq})
        if liq == "T" or contra == "EXT":
            agg, pas = (a.name, contra) if liq == "T" else ("EXT", a.name)
            side = o["side"] if liq == "T" else OPP[o["side"]]
            f = self.flow[(agg, pas)]
            f[0] += notional
            f[1] += 1
            wire.pub(self.tel, "FILL", {"t": wire.now_ns(), "s": o["s"], "px": px, "qty": qty, "agg": agg,
                                        "pas": pas, "agg_side": side, "notional": round(notional, 2)})

    @staticmethod
    def update_avg(a, sym, dq, px):
        """Average entry price: adding to a position averages in, reducing keeps it, flipping resets it."""
        old = a.pos[sym]
        new = old + dq
        if abs(new) < 1e-12:
            a.avg_px[sym] = 0.0
        elif old == 0 or (old > 0) == (dq > 0):
            a.avg_px[sym] = (a.avg_px[sym] * abs(old) + px * abs(dq)) / abs(new)
        elif (old > 0) != (new > 0):
            a.avg_px[sym] = px

    def rest(self, o):
        self.book[o["s"]][o["side"]].add(o)
        r = self.open_qty[(o["owner"], o["s"], o["side"])]
        r[0] += o["qty"]
        r[1] += 1
        self.orders[(o["owner"], o["cid"])] = o
        self.by_owner[o["owner"]][o["cid"]] = o

    def remove(self, o):
        if self.book[o["s"]][o["side"]].remove(o):
            r = self.open_qty[(o["owner"], o["s"], o["side"])]
            r[1] -= 1
            r[0] = r[0] - o["qty"] if r[1] else 0.0     # snap to exactly 0 so float dust can't build up
        self.orders.pop((o["owner"], o["cid"]), None)
        self.by_owner[o["owner"]].pop(o["cid"], None)

    # ------------------------------------------------------------------ market data
    def on_feed(self, topic, m):
        self.feed_msgs += 1
        if self.last_seq and m["seq"] > self.last_seq + 1:
            self.gaps += m["seq"] - self.last_seq - 1
        self.last_seq = m["seq"]
        sym = m["s"]
        ext = self.ext.get(sym)
        if ext is None:
            return
        if m["k"] == "Q":
            ext.update(bid=m["b"], ask=m["a"], bsz=m["bs"], asz=m["as"], mid=(m["b"] + m["a"]) / 2)
            self.recheck_resting(sym)
            ext["asz"] = self.sweep(sym, "B", lambda px: px >= ext["ask"], ext["asz"])
            ext["bsz"] = self.sweep(sym, "S", lambda px: px <= ext["bid"], ext["bsz"])
        else:
            ext["last"] = m["p"]
            if not ext["mid"]:
                return
            side = "S" if m["p"] >= ext["mid"] else "B"  # resting side hit by the outside aggressor
            self.sweep(sym, side, (lambda px: px >= m["p"]) if side == "B" else (lambda px: px <= m["p"]),
                       m["q"])

    def recheck_resting(self, sym):
        mid = self.ext[sym]["mid"]
        for side in ("B", "S"):
            reserved = defaultdict(float)
            for o in list(self.book[sym][side]):
                owner = o["owner"]
                projected = SIGN[side] * self.accts[owner].pos[sym] + reserved[owner] + o["qty"]
                limit = min(self.max_pos, o.get("position_limit") or self.max_pos)
                if projected * mid <= limit + 1e-6:
                    reserved[owner] += o["qty"]
                else:
                    self.remove(o)
                    self.accts[owner].n_cancels += 1
                    self.send(owner, {"t": "CXLD", "cid": o["cid"], "leaves": o["qty"], "reason": "risk limit"})

    def sweep(self, sym, side, crosses, size):
        """Outside market trades through resting internal orders on `side`: fill them passively at their price."""
        book = self.book[sym][side]
        while book and crosses(book.best()["px"]) and size > 1e-12:
            o = book.best()
            q = min(o["qty"], size)
            if o["qty"] - q <= 1e-12:
                self.remove(o)   # take it off the book first so the fill below sees a closed order
            self.sweeps.append([wire.now_ns(), o["owner"], sym, o["side"], o["px"], round(q, 8)])
            self.fill(o, o["px"], q, "M", "EXT")
            size -= q
        return size

    # ------------------------------------------------------------------ operator commands
    def on_cmd(self, c):
        cmd, a = c.get("cmd"), c.get("args") or {}
        applied = True
        who = a.get("agent")
        if cmd == "halt":
            self.halted = True
            msg = "trading HALTED (new orders rejected)"
        elif cmd == "resume":
            self.halted = False
            msg = "trading resumed"
        elif cmd == "kill" and who in self.accts:
            self.killed.add(who)
            self.cancel_owner(who)
            msg = f"kill switch ON for {who}"
        elif cmd == "unkill":
            self.killed.discard(who)
            msg = f"kill switch OFF for {who}"
        elif cmd == "risk":
            self.max_pos = max(1_000.0, float(a.get("max_pos", self.max_pos)))
            for sym in self.book:
                self.recheck_resting(sym)
            msg = f"position limit ${self.max_pos:,.0f} per symbol"
        elif cmd == "gateway" and a.get("tier") in self.gw_lat:
            self.gw_lat[a["tier"]][0] = max(0.01, float(a.get("ms", 1)))
            self.gw_lat[a["tier"]][1] = self.gw_lat[a["tier"]][0] / 3     # jitter scales with the mean
            msg = f"{a['tier']} gateway {self.gw_lat[a['tier']][0]:g} ms one-way"
        elif cmd == "cancel_all":
            n = len(self.orders)
            for owner in list(self.accts):
                self.cancel_owner(owner)
            msg = f"cancelled {n} resting orders"
        else:
            applied = False
            msg = f"ignored '{cmd}'"
        self.ctl.done(c, msg, applied=applied)

    # ------------------------------------------------------------------ telemetry
    def pump_markouts(self):
        now = time.perf_counter()
        while self.mo_heap and self.mo_heap[0][0] <= now:
            _, _, owner, sym, sgn, px, qty, h = heapq.heappop(self.mo_heap)
            mid = self.ext[sym]["mid"]
            acc = self.accts[owner].mo[h]
            acc[0] += sgn * (mid - px) * qty
            acc[1] += px * qty

    def recent_trace(self):
        """Every participant's last orders, oldest first."""
        return sorted((tr for d in self.trace.values() for tr in d), key=lambda tr: tr["t"])

    def snapshot(self):
        syms = {}
        for s, e in self.ext.items():
            book = {}
            for side, key in (("B", "bids"), ("S", "asks")):
                book[key] = [[p, round(q, 6), n] for p, q, n in self.book[s][side].depth(5)]
            syms[s] = dict(mid=e["mid"], bid=e["bid"], ask=e["ask"], bsz=e["bsz"], asz=e["asz"], last=e["last"],
                           spread_bps=round((e["ask"] - e["bid"]) / e["mid"] * 1e4, 3) if e["mid"] else None,
                           book=book)
        agents = {}
        now = time.time()
        for n, a in self.accts.items():
            mtm = sum(q * self.ext[s]["mid"] for s, q in a.pos.items())
            gross = sum(abs(q) * self.ext[s]["mid"] for s, q in a.pos.items())
            agents[n] = dict(
                kind=a.kind, strategy=a.strategy, desc=a.desc, connected=now - a.last_seen < 3.0,
                pnl=round(a.cash + mtm - a.fees, 2), cash=round(a.cash, 2), fees=round(a.fees, 2),
                pos={s: round(q, 6) for s, q in a.pos.items() if abs(q) > 1e-9}, gross=round(gross, 2),
                avg_px={s: a.avg_px[s] for s, q in a.pos.items() if abs(q) > 1e-9},
                volume=round(a.volume, 2), n_orders=a.n_orders, n_cancels=a.n_cancels, n_fills=a.n_fills,
                n_rejects=a.n_rejects, maker_vol=round(a.maker_vol, 2), taker_vol=round(a.taker_vol, 2),
                open_orders=len(self.by_owner[n]),
                lat={k: [wire.pctl(v, .5), wire.pctl(v, .99)] for k, v in a.lat.items()},
                markout_pnl={h: p for h, (p, _) in a.mo.items()},
                markout_bps={h: (round(p / no * 1e4, 3) if no else None) for h, (p, no) in a.mo.items()},
                state=a.state, killed=n in self.killed,
                book_orders=[[o["cid"], o["s"], o["side"], o["px"], round(o["qty"], 8)]
                             for o in list(self.by_owner[n].values())[:20]],
                **a.hb)
        return {"t": wire.now_ns(), "uptime_s": round(now - self.t_start, 1),
                "feed": {"msgs": self.feed_msgs, "last_seq": self.last_seq, "gaps": self.gaps},
                "symbols": syms, "agents": agents,
                "exchange": {"pid": os.getpid(), "halted": self.halted, "killed": sorted(self.killed), "max_pos": self.max_pos,
                             "gw_ms": self.gw_lat, "fees_bps": [config.TAKER_FEE_BPS, config.MAKER_REBATE_BPS],
                             "msgs_in": self.msgs_in, "msgs_out": self.msgs_out, "gw_queue": len(self.gw),
                             "resting": len(self.orders), "trace": self.recent_trace(),
                             "sweeps": list(self.sweeps), "ack": self.ctl.ack},
                "flow": [[k[0], k[1], round(v[0], 2), v[1]] for k, v in self.flow.items()]}

    # ------------------------------------------------------------------ loop
    def run(self):
        print(f"[exch] orders {config.bind(config.ORDER_PORT)}  telemetry {config.bind(config.TEL_PORT)}  "
              f"feed {config.feed_addr()}", flush=True)
        poller = zmq.Poller()
        poller.register(self.feed, zmq.POLLIN)
        poller.register(self.router, zmq.POLLIN)
        tel_next = time.perf_counter()
        while True:
            nxt = min([tel_next] + [h[0][0] for h in (self.gw, self.mo_heap) if h])
            timeout = max(0.0, (nxt - time.perf_counter()) * 1000)
            for sock, _ in poller.poll(min(timeout, 50)):
                while True:
                    try:
                        if sock is self.feed:
                            self.on_feed(*wire.recv_pub(sock, zmq.NOBLOCK))
                        else:
                            ident, body = sock.recv_multipart(zmq.NOBLOCK)
                            self.on_wire(ident, wire.json.loads(body))
                    except zmq.Again:
                        break
            for c in self.ctl.poll():
                self.on_cmd(c)
            self.pump_gateway()
            self.pump_markouts()
            if time.perf_counter() >= tel_next:
                tel_next = time.perf_counter() + config.TEL_INTERVAL_S
                wire.pub(self.tel, "TEL", self.snapshot())


if __name__ == "__main__":
    Exchange().run()
