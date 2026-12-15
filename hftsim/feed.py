"""Market data feed: replays recorded/synthetic CSVs in chronological order as if live.

Runs on the "exchange laptop". PUB on :5555 (colocated subscribers: exchange + HFT agents, and the
relay that forwards to remote clients).

Replay clock: the feed keeps a *virtual* data time `vt` that advances at `speed` x real time. Every
row whose timestamp is <= vt is published. Pausing just stops vt; changing speed re-anchors it.

Operator controls (control bus, topic CTL.feed):
  pause / resume        stop / restart the replay clock
  speed {x}             replay speed factor (0.1 .. 20)
  restart               jump back to the start of the file
  shock {bp}            news event: BTC gaps by bp now, each alt follows by beta*bp after its lag
  clear_shocks          remove all price offsets
"""
import argparse
import math
import os
import time
from collections import deque

import pandas as pd
import zmq

from hftsim import config, control, wire


def load():
    directory = config.market_data_dir()
    q = pd.read_csv(directory / "quotes.csv")
    t = pd.read_csv(directory / "trades.csv")
    q["k"], t["k"] = "Q", "T"
    df = pd.concat([q, t]).sort_values("timestamp", kind="stable").reset_index(drop=True)
    syms = set(config.SYMBOLS)
    df = df[df.symbol.isin(syms)]
    rows = []
    for r in df.itertuples(index=False):
        if r.k == "Q":
            rows.append((r.timestamp, f"Q.{r.symbol}", {"k": "Q", "s": r.symbol, "b": r.bid_price, "bs": r.bid_size,
                                                        "a": r.ask_price, "as": r.ask_size}))
        else:
            rows.append((r.timestamp, f"T.{r.symbol}", {"k": "T", "s": r.symbol, "p": r.price, "q": r.size}))
    return rows


class Feed:
    def __init__(self, rows, speed, loop):
        if not rows or not any(row["k"] == "Q" for _, _, row in rows):
            raise ValueError("Replay requires quotes for at least one configured symbol")
        if not math.isfinite(speed) or speed <= 0:
            raise ValueError("Replay speed must be finite and positive")
        if loop and rows[-1][0] <= rows[0][0]:
            raise ValueError("Looping replay requires at least two distinct timestamps")
        self.first_mid = {}
        self.scale = {}
        for ts, _, row in rows:
            prices = (row["b"], row["a"]) if row["k"] == "Q" else (row["p"],)
            sizes = (row["bs"], row["as"]) if row["k"] == "Q" else (row["q"],)
            if not math.isfinite(ts) or not all(math.isfinite(v) and v > 0 for v in prices):
                raise ValueError(f"Invalid price or timestamp at {ts}")
            if not all(math.isfinite(v) and v >= 0 for v in sizes) or (row["k"] == "Q" and row["b"] > row["a"]):
                raise ValueError(f"Invalid market data at {ts}")
            if row["k"] == "Q":
                self.first_mid.setdefault(row["s"], (row["b"] + row["a"]) / 2)
        self.rows, self.speed, self.loop_on = rows, speed, loop
        self.ctx = zmq.Context()
        self.sock = self.ctx.socket(zmq.PUB)
        self.sock.setsockopt(zmq.SNDHWM, 100000)
        self.sock.bind(config.bind(config.FEED_PORT))
        self.ctl = control.Listener(self.ctx, "feed")
        self.i, self.seq, self.loop = 0, 0, 0
        self.paused = False
        self.offset_bp = {s: 0.0 for s in config.SYMBOLS}   # price shift applied to everything published
        self.pending = []                                    # scheduled shocks: (due perf time, sym, bp)
        self.shocks = 0
        self.counts = {s: [0, 0] for s in config.SYMBOLS}    # quotes, trades sent per symbol
        self.last_px = {}
        self.tape = deque(maxlen=25)                         # last messages sent (shown on the console)
        self._anchor(rows[0][0])

    def _anchor(self, vt):
        """Pin data time vt to 'now' so future rows are scheduled relative to this moment."""
        self.vt0, self.wall0 = vt, time.perf_counter()

    def rewind(self):
        for sym, mid in self.last_px.items():
            shock = 1 + self.offset_bp[sym] * 1e-4
            self.scale[sym] = mid / (self.first_mid[sym] * shock)
        self.i = 0
        self._anchor(self.rows[0][0])

    def vt(self):
        if self.paused:
            return self.vt0
        return self.vt0 + (time.perf_counter() - self.wall0) * self.speed

    # ------------------------------------------------------------------ operator commands
    def on_cmd(self, c):
        cmd, a = c.get("cmd"), c.get("args") or {}
        applied = True
        if cmd == "pause" and not self.paused:
            self._anchor(self.vt())
            self.paused = True
            msg = "replay paused"
        elif cmd == "resume" and self.paused:
            self.paused = False
            self._anchor(self.vt0)
            msg = "replay resumed"
        elif cmd == "speed":
            v = self.vt()
            self.speed = min(20.0, max(0.1, float(a.get("x", 1))))
            self._anchor(v)
            msg = f"speed {self.speed:g}x"
        elif cmd == "restart":
            self.rewind()
            msg = "rewound to start of file"
        elif cmd == "shock":
            bp = float(a.get("bp", 0))
            now = time.perf_counter()
            for s, p in config.SYMBOLS.items():
                # the leader gaps immediately; followers move beta*bp after their lead-lag delay
                self.pending.append((now + p["lag_ms"] / 1000, s, p["beta"] * bp))
            self.shocks += 1
            msg = f"shock {bp:+g} bp on BTC (alts follow after their lag)"
        elif cmd == "clear_shocks":
            self.offset_bp = {s: 0.0 for s in config.SYMBOLS}
            self.pending.clear()
            msg = "price offsets cleared"
        else:
            applied = False
            msg = f"ignored '{cmd}'"
        self.ctl.done(c, msg, applied=applied)

    # ------------------------------------------------------------------ publishing
    def publish(self, ts, topic, row):
        m = dict(row)                       # rows are reused every loop, never mutate them
        sym = m["s"]
        f = self.scale.get(sym, 1.0) * (1 + self.offset_bp.get(sym, 0.0) * 1e-4)
        if m["k"] == "Q":
            m["b"], m["a"] = m["b"] * f, m["a"] * f
            self.counts[sym][0] += 1
            self.last_px[sym] = (m["b"] + m["a"]) / 2
        else:
            m["p"] *= f
            self.counts[sym][1] += 1
        self.seq += 1
        m["seq"], m["ts"], m["tf"] = self.seq, ts, wire.now_ns()
        wire.pub(self.sock, topic, m)
        self.tape.append(m)

    def status(self, rate):
        span = self.rows[-1][0] - self.rows[0][0]
        return {"src": "feed", "pid": os.getpid(), "seq": self.seq, "rate": round(rate, 1), "loop": self.loop,
                "progress": round((self.vt() - self.rows[0][0]) / span, 4) if span else 1.0, "speed": self.speed,
                "paused": self.paused, "row": self.i, "rows": len(self.rows),
                "data_ts": self.vt(), "span_s": span, "offset_bp": {s: round(v, 2) for s, v in self.offset_bp.items()},
                "shocks": self.shocks, "counts": self.counts, "last_px": self.last_px,
                "tape": list(self.tape)[-15:], "ack": self.ctl.ack, "t": wire.now_ns()}

    def run(self):
        print(f"[feed] {len(self.rows)} events, PUB {config.bind(config.FEED_PORT)}", flush=True)
        time.sleep(1.5)  # slow-joiner: give subscribers time to connect before the first message
        self._anchor(self.rows[0][0])
        stat_next = rate_t = time.time()
        rate_cnt, rate = 0, 0.0
        while True:
            for c in self.ctl.poll():
                self.on_cmd(c)
            now = time.perf_counter()
            while self.pending and min(self.pending)[0] <= now:
                p = min(self.pending)
                self.pending.remove(p)
                self.offset_bp[p[1]] += p[2]
            vt = self.vt()
            while self.i < len(self.rows) and self.rows[self.i][0] <= vt:
                self.publish(*self.rows[self.i])
                self.i += 1
                rate_cnt += 1
            if self.i >= len(self.rows):
                self.loop += 1
                print(f"[feed] end of data (loop {self.loop})", flush=True)
                if not self.loop_on:
                    break
                self.rewind()
            t = time.time()
            if t >= stat_next:
                rate = rate_cnt / max(1e-9, t - rate_t)
                rate_cnt, rate_t, stat_next = 0, t, t + 0.5
                wire.pub(self.sock, "STAT.FEED", self.status(rate))
            # sleep until the next row is due (or 2 ms max, so commands are picked up quickly)
            if self.paused or self.i >= len(self.rows):
                time.sleep(0.005)
            else:
                wait = (self.rows[self.i][0] - self.vt()) / self.speed
                if wait > 0.0015:
                    time.sleep(min(wait - 0.001, 0.002))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--speed", type=float, default=1.0, help="replay speed factor")
    ap.add_argument("--loop", action="store_true", help="restart from the beginning at end of file")
    a = ap.parse_args()
    Feed(load(), a.speed, a.loop).run()


if __name__ == "__main__":
    main()
