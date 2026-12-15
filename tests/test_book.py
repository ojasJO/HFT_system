"""Randomized tests for the order book and the matching engine.

1. BookSide against a reference model: a plain list of orders sorted by (price priority, arrival).
   Thousands of random adds / cancels / partial fills, and after every step the two must agree on
   the priority order, the best order and the depth.
2. The exchange under a random order flow (internal liquidity only), checking invariants after
   every message:
     * no crossed book between different owners (same owner may cross: self-trade prevention)
     * every trade has two sides: positions and cash sum to zero across accounts
     * the bookkeeping agrees: orders == book contents == by_owner, open_qty matches the orders
     * price-time priority: an aggressor always trades the best price first, oldest order first
"""
import random
import unittest
from unittest.mock import patch

from hftsim import config, wire
from hftsim.book import BookSide
from hftsim.exchange import Acct, Exchange

SYM = config.LEADER
TICK = config.SYMBOLS[SYM]["tick"]


class Reference:
    """Dumb but obviously right: every operation re-sorts the whole list."""

    def __init__(self, side):
        self.side, self.orders, self.seq = side, [], 0

    def add(self, o):
        self.seq += 1
        self.orders.append((self.seq, o))
        key = (lambda e: (-e[1]["px"], e[0])) if self.side == "B" else (lambda e: (e[1]["px"], e[0]))
        self.orders.sort(key=key)

    def remove(self, o):
        self.orders = [e for e in self.orders if e[1] is not o]

    def priority(self):
        return [o for _, o in self.orders]

    def depth(self, n):
        out = {}
        for o in self.priority():
            lv = out.setdefault(o["px"], [o["px"], 0.0, 0])
            lv[1] += o["qty"]
            lv[2] += 1
        return list(out.values())[:n]


class BookSideTests(unittest.TestCase):
    def check(self, book, ref):
        self.assertEqual([id(o) for o in book], [id(o) for o in ref.priority()])
        self.assertEqual(len(book), len(ref.orders))
        self.assertIs(book.best(), ref.priority()[0] if ref.orders else None)
        got = [[p, round(q, 9), n] for p, q, n in book.depth(5)]
        self.assertEqual(got, [[p, round(q, 9), n] for p, q, n in ref.depth(5)])
        for lvl in book.levels.values():           # the front of every queue is a live order
            self.assertTrue(lvl.orders[0]["_on_book"])

    def test_random_against_reference(self):
        for seed in range(30):
            rng = random.Random(seed)
            side = rng.choice("BS")
            book, ref, live = BookSide(side), Reference(side), []
            for _ in range(600):
                r = rng.random()
                if r < 0.5 or not live:
                    # few distinct prices so levels hold many orders and see cancels mid-queue
                    o = {"px": round(100 + rng.randint(-8, 8) * 0.5, 2), "qty": float(rng.randint(1, 9))}
                    book.add(o)
                    ref.add(o)
                    live.append(o)
                elif r < 0.85:
                    o = live.pop(rng.randrange(len(live)))
                    self.assertTrue(book.remove(o))
                    ref.remove(o)
                    self.assertFalse(book.remove(o))     # removing twice is a no-op
                else:
                    o = book.best()                      # partial fill of the best order
                    o["qty"] -= min(o["qty"] - 0.5, 1)
                self.check(book, ref)

    def test_empty(self):
        b = BookSide("S")
        self.assertIsNone(b.best())
        self.assertFalse(b)
        self.assertEqual(list(b), [])
        self.assertEqual(b.depth(5), [])


class ExchangeInvariantTests(unittest.TestCase):
    OWNERS = ["a", "b", "c", "d"]

    def setUp(self):
        with patch.object(config, "ORDER_PORT", 0), patch.object(config, "TEL_PORT", 0):
            self.ex = Exchange()
        self.addCleanup(self.ex.ctx.destroy, linger=0)
        for sock in (self.ex.feed, self.ex.router, self.ex.tel, self.ex.ctl.sock):
            self.addCleanup(sock.close, linger=0)
        # outside market far away with no size: every trade is between our own participants
        self.ex.ext[SYM].update(bid=50.0, ask=150.0, bsz=0.0, asz=0.0, mid=100.0)
        self.ex.max_pos = 10_000.0
        for name in self.OWNERS:
            self.ex.accts[name] = Acct(name)
        self.reports = []
        self.ex.send = lambda owner, msg: self.reports.append((owner, msg))
        p = patch.object(wire, "pub", lambda *a, **k: None)
        p.start()
        self.addCleanup(p.stop)

    def check_invariants(self):
        ex = self.ex
        bids, asks = list(ex.book[SYM]["B"]), list(ex.book[SYM]["S"])
        for b in bids:
            for a in asks:
                if b["owner"] != a["owner"]:
                    self.assertLess(b["px"], a["px"], "crossed between different owners")
        self.assertAlmostEqual(sum(a.pos[SYM] for a in ex.accts.values()), 0.0, places=9)
        self.assertAlmostEqual(sum(a.cash for a in ex.accts.values()), 0.0, places=5)
        on_book = {id(o) for o in bids + asks}
        self.assertEqual(on_book, {id(o) for o in ex.orders.values()})
        self.assertEqual(on_book, {id(o) for d in ex.by_owner.values() for o in d.values()})
        for (owner, sym, side), (qty, n) in ex.open_qty.items():
            mine = [o for o in ex.by_owner[owner].values() if o["s"] == sym and o["side"] == side]
            self.assertEqual(n, len(mine))
            self.assertAlmostEqual(qty, sum(o["qty"] for o in mine), places=9)
        for o in bids + asks:
            self.assertGreater(o["qty"], 1e-12)

    def test_random_flow(self):
        for seed in range(25):
            self.setUp()
            rng = random.Random(seed)
            cid = 0
            for _ in range(400):
                owner = rng.choice(self.OWNERS)
                mine = list(self.ex.by_owner[owner])
                r = rng.random()
                if r < 0.25 and mine:
                    self.ex.handle(owner, {"t": "CXL", "cid": rng.choice(mine)})
                elif r < 0.30:
                    self.ex.handle(owner, {"t": "CXLALL"})
                else:
                    cid += 1
                    tif = "IOC" if r > 0.85 else "GTC"
                    px = round(100 + rng.randint(-6, 6) * TICK * 10, 1)
                    self.ex.handle(owner, {"t": "NEW", "cid": f"o{cid}", "s": SYM, "side": rng.choice("BS"),
                                           "qty": float(rng.randint(1, 4)), "px": px, "tif": tif})
                self.check_invariants()

    def test_price_then_time_priority(self):
        ex = self.ex
        new = lambda who, cid, side, px, qty: ex.handle(who, {"t": "NEW", "cid": cid, "s": SYM, "side": side,
                                                             "px": px, "qty": qty, "tif": "GTC"})
        new("a", "a1", "S", 101.0, 1)     # worse price, first in
        new("b", "b1", "S", 100.0, 1)     # best price, older
        new("c", "c1", "S", 100.0, 1)     # best price, newer
        self.reports.clear()
        new("d", "d1", "B", 101.0, 2.5)   # takes b1, then c1, then half of a1
        fills = [(o, m["px"], m["qty"]) for o, m in self.reports if m["t"] == "FILL" and o != "d"]
        self.assertEqual(fills, [("b", 100.0, 1), ("c", 100.0, 1), ("a", 101.0, 0.5)])
        self.assertEqual(ex.orders["a", "a1"]["qty"], 0.5)

    def test_self_trade_prevention_skips_own_orders(self):
        ex = self.ex
        ex.handle("a", {"t": "NEW", "cid": "a1", "s": SYM, "side": "S", "px": 100.0, "qty": 1, "tif": "GTC"})
        ex.handle("b", {"t": "NEW", "cid": "b1", "s": SYM, "side": "S", "px": 100.5, "qty": 1, "tif": "GTC"})
        ex.handle("a", {"t": "NEW", "cid": "a2", "s": SYM, "side": "B", "px": 101.0, "qty": 1, "tif": "IOC"})
        self.assertIn(("a", "a1"), ex.orders)        # own order untouched
        self.assertNotIn(("b", "b1"), ex.orders)     # traded with b instead
        self.assertEqual(ex.accts["a"].pos[SYM], 1)


if __name__ == "__main__":
    unittest.main()
