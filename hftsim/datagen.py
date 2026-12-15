"""Synthetic market data with a built-in, exploitable structure:

* BTC is a jump-diffusion (the leader).
* Each alt = beta * BTC(t - lag) + OU idiosyncratic spread  ->  lead-lag (latency arb)
  and a mean-reverting cointegration spread (stat arb).
* Quotes are conflated (only emitted when the mid moves >= min_move_bps, plus heartbeats),
  trades arrive as a Poisson process at the touch.

Output uses the same CSV schema as legacy/data_recorder/rec.py, so real recordings work too.
"""
import argparse
import time

import numpy as np
import pandas as pd

from hftsim.config import DATA_DIR, LEADER, SYMBOLS

DT = 0.010  # 10 ms grid


def generate(minutes=10.0, seed=7, vol_bps_s=2.5, jump_every_s=6.0, jump_bps=12.0,
             half_spread_bps=1.2, min_move_bps=0.25, trade_rate=4.0, t0=None):
    rng = np.random.default_rng(seed)
    n = int(minutes * 60 / DT)
    t0 = time.time() if t0 is None else t0     # the backtest passes a fixed start so runs repeat exactly
    ts = t0 + np.arange(n) * DT

    sig = vol_bps_s * 1e-4 * np.sqrt(DT)
    jumps = (rng.random(n) < DT / jump_every_s) * rng.choice([-1, 1], n) * rng.uniform(0.5, 1.5, n) * jump_bps * 1e-4
    x_btc = np.cumsum(rng.normal(0, sig, n) + jumps)

    logpx = {}
    for sym, c in SYMBOLS.items():
        if sym == LEADER:
            x = x_btc
        else:
            lag = int(c["lag_ms"] / 1000 / DT)
            lagged = np.concatenate([np.zeros(lag), x_btc[: n - lag]])
            # OU spread, half-life ~20 s
            theta = np.log(2) / 20.0 * DT
            eps = rng.normal(0, sig * c["idio"] * 3, n)
            s = np.zeros(n)
            for i in range(1, n):
                s[i] = s[i - 1] * (1 - theta) + eps[i]
            x = c["beta"] * lagged + s
        logpx[sym] = np.log(c["px"]) + x

    quotes, trades = [], []
    for sym, c in SYMBOLS.items():
        mid = np.exp(logpx[sym])
        tick = c["tick"]
        hs = np.maximum(tick, np.round(mid * half_spread_bps * 1e-4 / tick) * tick)
        # only emit when moved enough (conflation) or heartbeat
        last = None
        for i in range(n):
            if last is None or abs(mid[i] / last - 1) * 1e4 >= min_move_bps or rng.random() < DT * 2:
                last = mid[i]
                bid = np.floor((mid[i] - hs[i]) / tick) * tick
                ask = np.ceil((mid[i] + hs[i]) / tick) * tick
                lvl = 60000.0 / mid[i]
                quotes.append((ts[i], sym, round(bid, 6), round(lvl * rng.lognormal(0, 0.5), 6),
                               round(ask, 6), round(lvl * rng.lognormal(0, 0.5), 6)))
        k = rng.poisson(trade_rate * n * DT)
        idx = np.sort(rng.integers(1, n, k))
        for i in idx:
            up = logpx[sym][i] >= logpx[sym][max(0, i - 50)]
            buy = rng.random() < (0.65 if up else 0.35)
            px = np.ceil((mid[i] + hs[i]) / tick) * tick if buy else np.floor((mid[i] - hs[i]) / tick) * tick
            trades.append((ts[i] + 0.001, sym, round(px, 6), round(20000.0 / mid[i] * rng.lognormal(0, 1.0), 6)))

    q = pd.DataFrame(quotes, columns=["timestamp", "symbol", "bid_price", "bid_size", "ask_price", "ask_size"])
    tr = pd.DataFrame(trades, columns=["timestamp", "symbol", "price", "size"])
    return q.sort_values("timestamp"), tr.sort_values("timestamp")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--minutes", type=float, default=10.0)
    ap.add_argument("--seed", type=int, default=7)
    a = ap.parse_args()
    DATA_DIR.mkdir(exist_ok=True)
    q, tr = generate(a.minutes, a.seed)
    q.to_csv(DATA_DIR / "quotes.csv", index=False)
    tr.to_csv(DATA_DIR / "trades.csv", index=False)
    (DATA_DIR / "active-recording").unlink(missing_ok=True)
    span = q.timestamp.max() - q.timestamp.min()
    print(f"wrote {len(q)} quotes, {len(tr)} trades over {span:.0f}s "
          f"({(len(q) + len(tr)) / span:.0f} msg/s) to {DATA_DIR}")


if __name__ == "__main__":
    main()
