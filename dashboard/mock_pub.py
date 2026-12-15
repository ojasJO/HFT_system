"""Fake exchange TEL/FILL + feed publisher for testing the dashboard. BTC leads alts by ~250 ms."""
import math
import random
import sys
import time
from collections import deque
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import zmq

from hftsim import config, wire

AGENTS = {
    "retail_momo": ("retail", "momentum"), "retail_dips": ("retail", "dip_limit"), "inst_twap": ("retail", "twap"),
    "hft_mm": ("hft", "market_maker"), "hft_latarb": ("hft", "lead_lag"), "hft_statarb": ("hft", "stat_arb"),
}
ctx = zmq.Context()
feed = ctx.socket(zmq.PUB); feed.bind(f"tcp://*:{config.FEED_PORT}")
tel = ctx.socket(zmq.PUB); tel.bind(f"tcp://*:{config.TEL_PORT}")
syms = list(config.SYMBOLS)
px = {s: config.SYMBOLS[s]["px"] for s in syms}
hist = deque(maxlen=200)  # BTC log-price history at 10ms steps
lp = 0.0
ag = {n: dict(pnl=0.0, volume=0.0, n_fills=0, maker_vol=0.0, taker_vol=0.0, n_orders=0) for n in AGENTS}
flow = {}
seq = 0; nmsgs = 0
t0 = time.time(); last_tel = 0; step = 0
while True:
    time.sleep(0.01); step += 1
    lp += random.gauss(0, 0.00015); hist.append(lp)
    if step % 2 == 0:
        for s in syms:
            c = config.SYMBOLS[s]
            if s == config.LEADER:
                x = lp
            else:
                k = min(len(hist) - 1, c["lag_ms"] // 10)
                x = c["beta"] * hist[-1 - k]
            idio = random.gauss(0, 0.00003 * c["idio"])
            px[s] = c["px"] * math.exp(x + idio)
            sp = px[s] * 0.00008
            seq += 1; nmsgs += 1
            now = time.time_ns()
            wire.pub(feed, "Q." + s, {"k": "Q", "s": s, "b": px[s] - sp / 2, "bs": 1.0, "a": px[s] + sp / 2, "as": 1.0,
                                       "seq": seq, "ts": now / 1e9, "tf": now})
    if random.random() < 0.3:
        n = random.choice(list(AGENTS)); p = random.choice([x for x in AGENTS if x != n] + ["EXT"])
        s = random.choice(syms); q = random.uniform(0.01, 2); notional = q * px[s]
        wire.pub(tel, "FILL", {"t": time.time_ns(), "s": s, "px": px[s], "qty": q, "agg": n, "pas": p,
                                "agg_side": random.choice("BS"), "notional": notional})
        a = ag[n]; a["volume"] += notional; a["n_fills"] += 1; a["taker_vol"] += notional
        a["pnl"] += random.gauss(0.5 if AGENTS[n][0] == "hft" else -0.4, 2)
        if p in ag:
            ag[p]["maker_vol"] += notional; ag[p]["volume"] += notional; ag[p]["n_fills"] += 1
        f = flow.setdefault((n, p), [0.0, 0]); f[0] += notional; f[1] += 1
    now = time.time()
    if now - last_tel >= 0.5:
        last_tel = now
        syd = {}
        for s in syms:
            c = config.SYMBOLS[s]; m = px[s]; sp = m * 0.00008
            syd[s] = {"mid": m, "bid": m - sp / 2, "ask": m + sp / 2, "bsz": 1, "asz": 1, "spread_bps": 0.8, "last": m,
                      "book": {"bids": [[m - sp / 2 - i * c["tick"] * 5, random.uniform(.1, 3), 2] for i in range(5)],
                               "asks": [[m + sp / 2 + i * c["tick"] * 5, random.uniform(.1, 3), 2] for i in range(5)]}}
        agd = {}
        for n, (k, st) in AGENTS.items():
            a = ag[n]; h = k == "hft"
            agd[n] = {"kind": k, "strategy": st, "desc": st, "connected": True, "pnl": a["pnl"], "cash": 0, "fees": 0,
                      "pos": {"BTCUSDT": random.uniform(-.5, .5)}, "gross": random.uniform(1e3, 5e4), "volume": a["volume"],
                      "n_orders": a["n_fills"] * 3, "n_cancels": a["n_fills"], "n_fills": a["n_fills"], "n_rejects": 0,
                      "maker_vol": a["maker_vol"], "taker_vol": a["taker_vol"], "open_orders": random.randint(0, 8),
                      "lat": {"md_ms": [0.2 if h else 45, 0.5 if h else 80], "think_ms": [0.05 if h else 3, 0.2 if h else 9],
                              "ord_ms": [0.1 if h else 30, 0.3 if h else 50], "t2t_ms": [0.4 if h else 80, 1 if h else 140]},
                      "markout_pnl": {"5s": (0.4 if h else -1.1) * 1e-4 * a["volume"]},
                      "markout_bps": {"100ms": (0.3 if h else -0.5), "1s": (0.5 if h else -0.8), "5s": (0.4 if h else -1.1), "30s": (0.2 if h else -1.5)},
                      "state": {"z": round(random.gauss(0, 1), 3), "inv": 0.1, "mode": "quoting"}}
        wire.pub(tel, "TEL", {"t": time.time_ns(), "uptime_s": now - t0, "feed": {"msgs": nmsgs, "last_seq": seq, "gaps": 0},
                               "symbols": syd, "agents": agd, "flow": [[a, p, v[0], v[1]] for (a, p), v in flow.items()]})
        wire.pub(feed, "STAT.FEED", {"src": "feed", "seq": seq, "rate": 80.0 + random.random() * 5, "loop": 0, "progress": 0.3,
                                      "speed": 1.0, "t": time.time_ns()})
