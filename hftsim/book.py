"""One side of an order book: price levels, each a FIFO queue of orders (price-time priority).

    keys    sorted list of level keys, best first (key = -px for bids, px for asks)
    levels  px -> Level(deque of orders, count of live ones)

Costs, with L = number of price levels on this side and n = orders on this side:
    add      O(1) to an existing level, O(L) to open a new one (insert into `keys`)
    remove   O(1) amortized; O(L) when it empties a level
    best     O(1)
L is small next to n (many orders share a price), which is what makes this faster than one big
sorted list of orders, where every insert and every cancel is O(n).

Cancelling an order in the middle of a queue doesn't search the queue: the order is only marked
off the book (o["_on_book"] = False) and skipped when the queue is read. The front of every queue is
always a live order (dead ones are popped as soon as they reach it), and a queue is rebuilt when it
holds more dead entries than live ones, so a level never grows without bound.
"""
import bisect
from collections import deque


class Level:
    __slots__ = ("px", "orders", "live")

    def __init__(self, px):
        self.px = px
        self.orders = deque()
        self.live = 0


class BookSide:
    def __init__(self, side):
        assert side in ("B", "S")
        self.side = side
        self.keys = []
        self.levels = {}
        self.n = 0

    def _key(self, px):
        return -px if self.side == "B" else px

    def __len__(self):
        return self.n

    def __bool__(self):
        return self.n > 0

    def add(self, o):
        px = o["px"]
        lvl = self.levels.get(px)
        if lvl is None:
            lvl = self.levels[px] = Level(px)
            bisect.insort(self.keys, self._key(px))
        lvl.orders.append(o)
        lvl.live += 1
        self.n += 1
        o["_on_book"] = True

    def remove(self, o):
        """Take o off the book. Returns False if it wasn't on it."""
        if not o.get("_on_book"):
            return False
        o["_on_book"] = False
        px = o["px"]
        lvl = self.levels[px]
        lvl.live -= 1
        self.n -= 1
        if lvl.live == 0:
            del self.levels[px]
            del self.keys[bisect.bisect_left(self.keys, self._key(px))]
        elif lvl.orders[0] is o:
            lvl.orders.popleft()
            while not lvl.orders[0]["_on_book"]:     # keep a live order at the front
                lvl.orders.popleft()
        elif len(lvl.orders) > 2 * lvl.live + 16:
            lvl.orders = deque(x for x in lvl.orders if x["_on_book"])
        return True

    def best(self):
        """The order with the highest priority, or None."""
        if not self.keys:
            return None
        k = self.keys[0]
        return self.levels[-k if self.side == "B" else k].orders[0]

    def __iter__(self):
        """Live orders in priority order. Don't add or remove while iterating; use list(side) for that."""
        for k in self.keys:
            for o in self.levels[-k if self.side == "B" else k].orders:
                if o["_on_book"]:
                    yield o

    def depth(self, n):
        """Top n levels as [[px, qty, orders], ...]."""
        out = []
        for k in self.keys[:n]:
            lvl = self.levels[-k if self.side == "B" else k]
            out.append([lvl.px, sum(o["qty"] for o in lvl.orders if o["_on_book"]), lvl.live])
        return out
