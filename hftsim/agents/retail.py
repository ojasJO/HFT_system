"""Retail / slow clients. They read market data through the relay and talk to the exchange over a
~30 ms link, so every decision is based on a market that is ~70 ms old by the time it lands."""
import random
import time
from collections import deque

from hftsim import config
from hftsim.agents.base import Agent


class RetailMomentum(Agent):
    """Chases short-term moves with market orders and holds for a random time. Pure noise/trend
    flow: what HFT market makers like to trade against."""
    name, kind, strategy = "retail_momo", "retail", "momentum chaser"
    desc = "Buys what just went up, sells what just went down, market orders, holds 5-30 s"
    timer_s = 0.5
    PARAMS = {"trigger_bps": (0.5, 10.0, "2 s move needed to chase, bp"),
              "trade_prob": (0.0, 1.0, "chance to look for a trade each 0.5 s"),
              "notional": (1_000, 50_000, "order size, USD")}

    def __init__(self, notional=15_000, trigger_bps=1.5, trade_prob=0.25):
        super().__init__()
        self.notional, self.trigger_bps, self.trade_prob = notional, trigger_bps, trade_prob
        self.exit_at = {}     # sym -> time to flatten
        self.trades = 0

    def on_timer(self, now):
        for sym, t in list(self.exit_at.items()):
            if self.open_orders(sym):
                continue
            if abs(self.pos[sym]) < 0.5e-8:
                del self.exit_at[sym]
            elif now >= t:
                self.market(sym, "S" if self.pos[sym] > 0 else "B", abs(self.pos[sym]))
        if random.random() > self.trade_prob or not self.quotes:
            return
        sym = random.choice(list(self.quotes))
        if sym in self.exit_at:
            return
        mv = self.move_bps(sym, 2.0)
        if abs(mv) >= self.trigger_bps:
            self.market(sym, "B" if mv > 0 else "S", self.notional / self.mid(sym))
            self.exit_at[sym] = now + random.uniform(5, 30)
            self.trades += 1

    def reset(self):
        self.exit_at.clear()

    def state(self):
        return {"entries": self.trades, "holding": len(self.exit_at), "trigger_bps": self.trigger_bps}


class RetailDipBuyer(Agent):
    """Leaves GTC limit orders a few bps away from the mid and only refreshes them every few seconds.
    The orders go stale whenever the market moves, so they are filled exactly when it is bad for
    them (adverse selection): its markouts should be clearly negative."""
    name, kind, strategy = "retail_dips", "retail", "resting limit orders"
    desc = "Bids/offers 3 bps from mid, refreshed every 8 s"
    timer_s = 8.0
    PARAMS = {"offset_bps": (0.5, 20.0, "distance of the limit orders from mid, bp"),
              "notional": (1_000, 50_000, "order size, USD")}

    def __init__(self, notional=10_000, offset_bps=3.0, max_pos_notional=60_000):
        super().__init__()
        self.notional, self.offset_bps, self.max_pos = notional, offset_bps, max_pos_notional

    def on_timer(self, now):
        self.cancel_all()
        for sym in self.quotes:
            m = self.mid(sym)
            q = self.notional / m
            inv = self.pos[sym] * m
            if inv + self.notional <= self.max_pos:
                self.order(sym, "B", q, self.round_px(sym, m * (1 - self.offset_bps * 1e-4), "B"), position_limit=self.max_pos)
            if inv - self.notional >= -self.max_pos:
                self.order(sym, "S", q, self.round_px(sym, m * (1 + self.offset_bps * 1e-4), "S"), position_limit=self.max_pos)

    def state(self):
        return {"resting": len(self.open), "offset_bps": self.offset_bps,
                "inventory_usd": round(sum(q * (self.mid(s) or 0) for s, q in self.pos.items()))}


class InstitutionalTWAP(Agent):
    """An institution working a large parent order: split into equal child market orders every few
    seconds (TWAP). Measures implementation shortfall = how much worse the average fill was than the
    mid at the moment the parent order started."""
    name, kind, strategy = "inst_twap", "retail", "TWAP execution"
    desc = "Works $200k parent orders over 2 min in 30 slices; alternates buy/sell"
    timer_s = 4.0
    PARAMS = {"parent_notional": (20_000, 240_000, "parent order size, USD (risk limit 250k)"),
              "slices": (5, 60, "child orders per parent")}

    def __init__(self, parent_notional=200_000, slices=30, sym_cycle=("BTCUSDT", "ETHUSDT")):
        super().__init__()
        self.parent_notional, self.slices, self.sym_cycle = parent_notional, slices, sym_cycle
        self.parent = None
        self.n_parents = 0
        self.completed = 0
        self.last_shortfall = None
        self.done_parents = deque(maxlen=12)   # finished parents, newest last

    def _start_parent(self):
        sym = self.sym_cycle[self.n_parents % len(self.sym_cycle)]
        if self.mid(sym) is None:
            return
        side = "B" if (self.n_parents // len(self.sym_cycle)) % 2 == 0 else "S"
        self.parent = dict(s=sym, side=side, arrival=self.mid(sym), left=self.slices, n=self.slices,
                           child_qty=round(self.parent_notional / self.mid(sym) / self.slices, 8), children=set(),
                           filled=0.0, cost=0.0, t0=time.time(), id=self.n_parents + 1)
        self.signal(f"parent #{self.n_parents + 1} {'BUY' if side == 'B' else 'SELL'} ${self.parent_notional:,.0f} "
                    f"{sym} over {self.slices} slices, arrival {self.parent['arrival']:,.2f}")

    def on_timer(self, now):
        if self.parent is None:
            self._start_parent()
            return
        p = self.parent
        if p["left"] > 0:
            self.why = f"parent #{p['id']} slice {p['n'] - p['left'] + 1}/{p['n']}"
            cid = self.market(p["s"], p["side"], p["child_qty"])
            if cid is not None:
                p["children"].add(cid)
            p["left"] -= 1
        elif p["children"].isdisjoint(self.open):
            self.last_shortfall = self.shortfall()
            status = "DONE" if abs(p["filled"] - p["n"] * p["child_qty"]) < 0.5e-8 else "INCOMPLETE"
            self.done_parents.append(self._parent_row(p, status))
            self.n_parents += 1
            self.completed += status == "DONE"
            self.parent = None

    def reset(self):
        if self.parent:
            self.done_parents.append(self._parent_row(self.parent, "CANCELLED"))
        self.parent = None

    def _parent_row(self, p, status):
        return {"id": p["id"], "s": p["s"], "side": p["side"], "qty": round(p["child_qty"] * p["n"], 8),
                "filled": round(p["filled"], 8), "avg": round(p["cost"] / p["filled"], 6) if p["filled"] else None,
                "arrival": p["arrival"], "slices": [p["n"] - p["left"], p["n"]], "t0": p["t0"],
                "elapsed": round(time.time() - p["t0"], 1), "shortfall": self.shortfall() if p is self.parent else None,
                "status": status}

    def detail(self):
        rows = list(self.done_parents)
        if self.parent:
            rows.append(self._parent_row(self.parent, "WORKING"))
        return {"parents": rows[::-1], "interval_s": self.timer_s}

    def on_fill(self, r):
        p = self.parent
        if p and r["cid"] in p["children"]:
            p["filled"] += r["qty"]
            p["cost"] += r["qty"] * r["px"]

    def shortfall(self):
        p = self.parent
        if not p or not p["filled"]:
            return None
        avg = p["cost"] / p["filled"]
        sgn = 1 if p["side"] == "B" else -1
        return round(sgn * (avg / p["arrival"] - 1) * 1e4, 2)   # bps, + = paid more than arrival

    def state(self):
        p = self.parent or {}
        return {"parent": f"{p.get('side', '-')} {p.get('s', '-')}",
                "progress_pct": round(100 * (p["filled"] / (p["child_qty"] * p["n"]))) if p else 0,
                "shortfall_bps": self.shortfall(), "last_parent_shortfall_bps": self.last_shortfall,
                "parents_done": self.completed}


AGENTS = [RetailMomentum, RetailDipBuyer, InstitutionalTWAP]
_ = config  # config used by subclasses' helpers
