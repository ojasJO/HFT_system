"""Backtest: the whole market in one process, on a simulated clock, reproducible from a seed.

The live system runs in real time over sockets, so no two runs are the same (OS scheduling, the
network, when you pressed a button). Here the *same* Exchange and agent classes run, but:

  * every clock they read (time.time, time.perf_counter, wire.now_ns) is one simulated clock
  * sockets are replaced by direct calls, and every network hop is an event in a time-ordered queue:
        feed -> exchange        colocated, ~0.05 ms
        feed -> HFT agents      colocated, ~0.3 ms
        feed -> relay -> retail delay +- jitter (FIFO per link, like the relay), with loss
        agent <-> exchange      the exchange's own gateway model (per-tier latency, unchanged)
  * the market itself comes from hftsim.datagen with the same seed
  * all randomness (retail decisions, network jitter, session ids) is seeded

so `run(Scenario(seed=3))` gives the same fills and the same P&L every time, on any machine.
Strategy compute time is not modelled (deciding is instant); only network and gateway delays are.

    python -m hftsim.backtest --seed 3 --minutes 5
    python -m hftsim.backtest --seed 3 --relay-ms 100
"""
import argparse
import hashlib
import heapq
import itertools
import json
import random
import uuid
import io
from contextlib import ExitStack, redirect_stdout
from dataclasses import dataclass, field, asdict
from types import SimpleNamespace
from unittest.mock import patch

from hftsim import config, datagen, wire
from hftsim.agents import base, hft, retail
from hftsim.agents.__main__ import REGISTRY
from hftsim import exchange as exchange_mod

T0 = 1_800_000_000.0     # fixed data start time (epoch seconds), so timestamps repeat too


@dataclass
class Scenario:
    seed: int = 1
    minutes: float = 5.0
    relay_ms: float = config.RELAY_DELAY_MS          # retail market data delay (mean)
    relay_jitter_ms: float = config.RELAY_JITTER_MS
    relay_drop: float = config.RELAY_DROP
    colo_md_ms: float = 0.3                          # feed -> HFT box
    hft_gw_ms: float = config.GATEWAY_LATENCY_MS["hft"][0]
    retail_gw_ms: float = config.GATEWAY_LATENCY_MS["retail"][0]
    # retail_arb exists for the live race; leaving it out keeps the published runs exactly as they were
    agents: list = field(default_factory=lambda: [n for n in REGISTRY if n != "retail_arb"])


class Clock:
    """The one clock everybody reads. Seconds (float) and nanoseconds (int) of simulated time."""

    def __init__(self, t):
        self.t = t

    def time(self):
        return self.t

    def ns(self):
        return int(round(self.t * 1e9))

    def module(self):
        """Something that looks like the `time` module, for patching into the simulated code."""
        return SimpleNamespace(time=self.time, perf_counter=self.time, monotonic=self.time,
                               time_ns=self.ns, sleep=lambda s: None)


class _Capture:
    """Stands in for a zmq socket: hands every multipart message to a callback."""

    def __init__(self, fn):
        self.send_multipart = fn

    def close(self, *a, **k):
        pass


def market_rows(sc):
    q, t = datagen.generate(minutes=sc.minutes, seed=sc.seed, t0=T0)
    rows = []
    for r in q.itertuples(index=False):
        rows.append((r.timestamp, 0, {"k": "Q", "s": r.symbol, "b": r.bid_price, "bs": r.bid_size,
                                      "a": r.ask_price, "as": r.ask_size}))
    for r in t.itertuples(index=False):
        rows.append((r.timestamp, 1, {"k": "T", "s": r.symbol, "p": r.price, "q": r.size}))
    rows.sort(key=lambda x: (x[0], x[1]))       # stable: quotes before trades at the same instant
    return rows


class Sim:
    def __init__(self, sc):
        self.sc = sc
        self.rng = random.Random(sc.seed)
        self.clock = Clock(T0)
        self.q = []                       # (t, n, fn, args)
        self.n = itertools.count()
        self.fills = []                   # every print the exchange published
        self.link_last = {}               # relay link FIFO per agent

    def at(self, t, fn, *args):
        heapq.heappush(self.q, (t, next(self.n), fn, args))

    # ------------------------------------------------------------------ setup
    def build(self, stack):
        sc, clock = self.sc, self.clock
        fake_time = clock.module()
        for mod in (exchange_mod, base, hft, retail):
            stack.enter_context(patch.object(mod, "time", fake_time))
        stack.enter_context(patch.object(wire, "now_ns", clock.ns))
        # module-level random (retail decisions, exchange gateway jitter) -> our seeded generator
        for mod in (exchange_mod, retail):
            stack.enter_context(patch.object(mod, "random", self.rng))
        ids = (uuid.UUID(int=self.rng.getrandbits(128)) for _ in itertools.count())
        stack.enter_context(patch.object(base.uuid, "uuid4", lambda: next(ids)))
        stack.enter_context(patch.object(config, "ORDER_PORT", 0))
        stack.enter_context(patch.object(config, "TEL_PORT", 0))

        ex = self.ex = exchange_mod.Exchange()
        stack.callback(ex.ctx.destroy, linger=0)
        for s in (ex.feed, ex.router, ex.tel, ex.ctl.sock):
            s.close(linger=0)
        ex.gw_lat = {"hft": [sc.hft_gw_ms, sc.hft_gw_ms / 2], "retail": [sc.retail_gw_ms, sc.retail_gw_ms / 3]}
        ex.router = _Capture(self._to_agent)
        ex.tel = _Capture(self._tel)

        self.agents = {}
        for name in sc.agents:
            cls = REGISTRY[name]
            a = cls.__new__(cls)
            a._send = lambda msg, a=a: self._to_exchange(a, msg)   # instance attr, set before __init__
            with patch.object(base.zmq, "Context", _NoZmq), patch.object(base.control, "Listener", _NoListener):
                cls.__init__(a)
            self.agents[name] = a
            a._sim_next_timer = clock.t + a.timer_s
            a._sim_next_login = clock.t + 0.5
        return self

    # ------------------------------------------------------------------ wiring
    def _to_exchange(self, a, msg):
        # the exchange applies the gateway latency itself (Exchange._enqueue), like in the live system
        self.ex.on_wire(a.name.encode(), json.loads(wire.dumps({**msg, "session": a.session})))
        return True             # delivered (Agent._send's contract: False = dropped)

    def _to_agent(self, parts):
        owner, body = parts
        a = self.agents.get(owner.decode())
        if a is not None:
            a._on_report(json.loads(body))

    def _tel(self, parts):
        if parts[0] == b"FILL":
            self.fills.append(json.loads(parts[1]))

    def _md(self, a, topic, m):
        a._on_md(topic, dict(m))

    def publish(self, ts, seq, row):
        """The feed sends one message: schedule its arrival at every subscriber."""
        sc = self.sc
        m = {**row, "seq": seq, "ts": ts, "tf": self.clock.ns()}
        topic = ("Q." if row["k"] == "Q" else "T.") + row["s"]
        self.at(ts + 0.00005, self.ex.on_feed, topic, m)
        for a in self.agents.values():
            if a.kind == "hft":
                d = max(0.0, self.rng.gauss(sc.colo_md_ms, sc.colo_md_ms / 4)) / 1000
                self.at(ts + d, self._md, a, topic, m)
            else:
                if self.rng.random() < sc.relay_drop:
                    continue
                d = max(0.0, self.rng.gauss(sc.relay_ms, sc.relay_jitter_ms / 2)) / 1000
                t = max(ts + d, self.link_last.get(a.name, 0.0))     # one link never reorders
                self.link_last[a.name] = t
                self.at(t, self._md, a, topic, m)

    # ------------------------------------------------------------------ main loop
    def run(self):
        clock, ex = self.clock, self.ex
        rows = market_rows(self.sc)
        for seq, (ts, _, row) in enumerate(rows, 1):
            self.at(ts, self.publish, ts, seq, row)
        end = rows[-1][0]
        while True:
            # the next thing to happen: a scheduled event, a gateway release, a markout, an agent timer
            cands = [self.q[0][0]] if self.q else []
            if ex.gw:
                cands.append(ex.gw[0][0])
            if ex.mo_heap:
                cands.append(ex.mo_heap[0][0])
            timers = [min(a._sim_next_timer, a._sim_next_login) for a in self.agents.values()]
            if not cands:
                break
            t = min(cands + timers)
            if t > end + 31:               # let the last markouts (30 s) mature, then stop
                break
            clock.t = max(clock.t, t)
            if self.q and self.q[0][0] <= t:
                _, _, fn, args = heapq.heappop(self.q)
                fn(*args)
            ex.pump_gateway()
            ex.pump_markouts()
            for a in self.agents.values():
                if clock.t >= a._sim_next_timer:
                    a._sim_next_timer = clock.t + a.timer_s
                    if a.synced and not a.paused and not a.flattening and clock.t <= end:
                        a.on_timer(clock.t)
                if clock.t >= a._sim_next_login:
                    a._sim_next_login = clock.t + 0.5
                    if not a.synced:
                        a._login()
        return self.results()

    def results(self):
        snap = self.ex.snapshot()
        out = {"scenario": asdict(self.sc), "agents": {}, "prints": len(self.fills)}
        for name, a in snap["agents"].items():
            out["agents"][name] = {k: a[k] for k in ("kind", "pnl", "fees", "volume", "n_orders", "n_fills",
                                                     "n_cancels", "n_rejects", "maker_vol", "taker_vol",
                                                     "markout_bps", "markout_pnl", "pos")}
        for name, acct in self.ex.accts.items():      # raw markout sums, so groups can be aggregated exactly
            out["agents"][name]["markout_raw"] = {h: [round(p, 4), round(no, 2)] for h, (p, no) in acct.mo.items()}
        out["flow"] = [[agg, pas, round(n, 2), c] for (agg, pas), (n, c) in sorted(self.ex.flow.items())]
        # one number that changes if anything at all about the run changes
        out["fingerprint"] = hashlib.sha256(json.dumps(self.fills, sort_keys=True).encode()).hexdigest()[:16]
        return out


class _NoZmq:
    """Agents build sockets in __init__; in the backtest nothing is ever sent on them."""

    def socket(self, *a):
        return SimpleNamespace(setsockopt=lambda *a: None, setsockopt_string=lambda *a: None,
                               connect=lambda *a: None, subscribe=lambda *a: None, close=lambda *a, **k: None)


class _NoListener:
    def __init__(self, *a, **k):
        self.ack = {}

    def poll(self):
        return []

    def done(self, *a, **k):
        pass


def run(sc):
    with ExitStack() as stack:
        stack.enter_context(redirect_stdout(io.StringIO()))     # the nodes' own log lines
        return Sim(sc).build(stack).run()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--minutes", type=float, default=5.0)
    ap.add_argument("--relay-ms", type=float, default=config.RELAY_DELAY_MS)
    ap.add_argument("--hft-gw-ms", type=float, default=config.GATEWAY_LATENCY_MS["hft"][0])
    a = ap.parse_args()
    r = run(Scenario(seed=a.seed, minutes=a.minutes, relay_ms=a.relay_ms,
                     relay_jitter_ms=a.relay_ms * config.RELAY_JITTER_MS / config.RELAY_DELAY_MS, hft_gw_ms=a.hft_gw_ms))
    print(f"seed {a.seed}  relay {a.relay_ms:g} ms  hft gateway {a.hft_gw_ms:g} ms  prints {r['prints']:,}"
          f"  fingerprint {r['fingerprint']}")
    print(f"{'agent':<13}{'pnl $':>11}{'fees $':>9}{'volume $':>13}{'fills':>7}{'mkout 1s bp':>13}{'mkout 5s bp':>13}")
    for n, x in sorted(r["agents"].items(), key=lambda kv: -kv[1]["pnl"]):
        mb = x["markout_bps"]
        f = lambda v: "-" if v is None else f"{v:+.2f}"
        print(f"{n:<13}{x['pnl']:>11,.0f}{x['fees']:>9,.0f}{x['volume']:>13,.0f}{x['n_fills']:>7}"
              f"{f(mb['1s']):>13}{f(mb['5s']):>13}")


if __name__ == "__main__":
    main()
