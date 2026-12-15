"""Matching engine benchmark.

Drives the exchange's order handler directly (no sockets, no gateway delay) with a seeded random
order flow and measures how long each message takes to process.

The flow is a market that keeps roughly `--depth` orders resting on the book:
  * limit orders placed a random number of ticks away from the mid, on either side (they rest)
  * cancels of a random resting order
  * marketable IOC orders that sweep a few levels of the book
The outside (feed) market is switched off, so every fill is against the internal book.

    python bench/bench_matching.py                 # default: 200k messages, 1k and 10k resting
    python bench/bench_matching.py --depth 50000 --n 100000
"""
import argparse
import gc
import random
import statistics
import sys
import time
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from hftsim import config, wire          # noqa: E402
from hftsim.exchange import Acct, Exchange  # noqa: E402

SYM = config.LEADER
MID = 60_000.0
TICK = config.SYMBOLS[SYM]["tick"]
ACCOUNTS = [f"trader{i}" for i in range(20)]


def make_exchange():
    with patch.object(config, "ORDER_PORT", 0), patch.object(config, "TEL_PORT", 0):
        ex = Exchange()
    # no outside liquidity: the outside quote is very wide with zero size
    ex.ext[SYM].update(bid=MID * 0.5, ask=MID * 1.5, bsz=0.0, asz=0.0, mid=MID)
    ex.max_pos = float("inf")
    ex.send = lambda owner, msg: None     # exec reports would go to the gateway queue
    for name in ACCOUNTS:
        ex.accts[name] = Acct(name, kind="hft")
    return ex


def flow(rng, ex, n_cid):
    """Next message for the steady-state flow: (owner, msg)."""
    owner = rng.choice(ACCOUNTS)
    r = rng.random()
    if r < 0.30 and ex.orders:
        # cancel: pick a random resting order of any owner (dict keys -> list is O(n), so sample by retry)
        key = rng.choice(ex._bench_keys)
        if key in ex.orders:
            return key[0], {"t": "CXL", "cid": key[1]}
    side = rng.choice("BS")
    if r > 0.92:
        # marketable IOC: crosses up to ~5 ticks into the book
        px = MID + (5 + rng.randint(0, 5)) * TICK * (1 if side == "B" else -1)
        return owner, {"t": "NEW", "cid": f"c{next(n_cid)}", "s": SYM, "side": side, "qty": rng.choice((1, 2, 5)),
                       "px": round(px, 1), "tif": "IOC"}
    # passive limit: 1..200 ticks behind the mid
    off = int(rng.expovariate(1 / 40)) + 1
    px = MID - off * TICK if side == "B" else MID + off * TICK
    return owner, {"t": "NEW", "cid": f"c{next(n_cid)}", "s": SYM, "side": side, "qty": rng.choice((1, 1, 2, 3, 5)),
                   "px": round(px, 1), "tif": "GTC"}


def run(depth, n, seed):
    rng = random.Random(seed)
    ex = make_exchange()
    ex._bench_keys = []
    counter = iter(range(10**9))
    with patch.object(wire, "pub", lambda *a, **k: None):
        # build the resting book first (not timed)
        while len(ex.orders) < depth:
            side = rng.choice("BS")
            off = int(rng.expovariate(1 / 40)) + 6
            px = MID - off * TICK if side == "B" else MID + off * TICK
            owner, cid = rng.choice(ACCOUNTS), f"c{next(counter)}"
            ex.handle(owner, {"t": "NEW", "cid": cid, "s": SYM, "side": side, "qty": 1, "px": round(px, 1), "tif": "GTC"})
            ex._bench_keys.append((owner, cid))
        ex.trace.clear()
        ex.mo_heap.clear()

        lat = []
        gc.collect()
        gc.disable()
        t_all = time.perf_counter_ns()
        for i in range(n):
            owner, msg = flow(rng, ex, counter)
            t0 = time.perf_counter_ns()
            ex.handle(owner, msg)
            lat.append(time.perf_counter_ns() - t0)
            if msg["t"] == "NEW" and msg["tif"] == "GTC":
                ex._bench_keys.append((owner, msg["cid"]))
            # keep the book near the target depth
            if len(ex.orders) > depth * 1.05 and i % 64 == 0:
                for key in rng.sample(ex._bench_keys, 64):
                    if key in ex.orders:
                        ex.handle(key[0], {"t": "CXL", "cid": key[1]})
            if i % 50_000 == 0:
                ex._bench_keys = [k for k in ex._bench_keys if k in ex.orders]
                ex.mo_heap.clear()
        total = time.perf_counter_ns() - t_all
        gc.enable()

    lat.sort()
    q = lambda p: lat[min(len(lat) - 1, int(p * len(lat)))] / 1e3
    fills = sum(a.n_fills for a in ex.accts.values())
    return dict(depth=depth, msgs=n, msgs_per_s=n / (total / 1e9), p50_us=q(0.5), p99_us=q(0.99),
                p999_us=q(0.999), max_us=lat[-1] / 1e3, mean_us=statistics.fmean(lat) / 1e3,
                resting_end=len(ex.orders), fills=fills)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--depth", type=int, nargs="+", default=[1_000, 10_000])
    ap.add_argument("--n", type=int, default=200_000)
    ap.add_argument("--seed", type=int, default=7)
    a = ap.parse_args()
    print(f"{'resting':>8} {'msgs/s':>10} {'mean us':>8} {'p50 us':>7} {'p99 us':>8} {'p99.9 us':>9} {'max us':>8} {'fills':>8}")
    for d in a.depth:
        r = run(d, a.n, a.seed)
        print(f"{r['depth']:>8,} {r['msgs_per_s']:>10,.0f} {r['mean_us']:>8.1f} {r['p50_us']:>7.1f} {r['p99_us']:>8.1f}"
              f" {r['p999_us']:>9.1f} {r['max_us']:>8.0f} {r['fills']:>8,}", flush=True)


if __name__ == "__main__":
    main()
