"""High-frequency clients. They are colocated: market data straight from the feed (no relay hop) and
a ~0.1 ms gateway link, so they act on information retail clients will only see ~70 ms later."""
import time
from collections import deque

import numpy as np

from hftsim import config
from hftsim.agents.base import Agent

ALTS = [s for s in config.SYMBOLS if s != config.LEADER]


class MarketMaker(Agent):
    """Quotes both sides inside the outside spread on every symbol and earns the spread from flow that
    crosses it. Two defences against being picked off:
      * inventory skew: shift both quotes against the position so it mean-reverts to flat;
      * toxicity guard: when BTC jumps, pull alt quotes for a moment, because the alts are about to
        follow (BTC leads) and any resting alt quote is now mispriced."""
    name, kind, strategy = "hft_mm", "hft", "market making"
    desc = "Quotes inside the spread with inventory skew; pulls alt quotes when BTC jumps"
    timer_s = 0.25
    PARAMS = {"edge": (0.1, 1.0, "quote distance, fraction of half-spread"),
              "skew_bps": (0.0, 5.0, "inventory skew at max inventory, bp"),
              "guard_bps": (0.5, 10.0, "BTC move that pulls alt quotes, bp"),
              "notional": (2_000, 50_000, "size per quote, USD")}

    def __init__(self, notional=15_000, edge=0.6, skew_bps=1.5, max_inv=100_000,
                 guard_bps=2.5, guard_window=0.3, cooldown=0.5, requote_bps=0.3):
        super().__init__()
        self.notional, self.edge, self.skew_bps, self.max_inv = notional, edge, skew_bps, max_inv
        self.guard_bps, self.guard_window, self.cooldown, self.requote_bps = guard_bps, guard_window, cooldown, requote_bps
        self.live = {}            # (sym, side) -> (cid, px)
        self.pause_until = {}     # sym -> time
        self.guard_trips = 0
        self.requotes = {}        # sym -> number of quote replacements
        self.fair = {}            # sym -> (fair, half spread, skew bp) at the last quote

    def on_quote(self, sym, q):
        now = time.time()
        mv = self.move_bps(sym, self.guard_window) if sym == config.LEADER else 0
        if abs(mv) >= self.guard_bps:
            if any(self.pause_until.get(a, 0) < now for a in ALTS):
                self.guard_trips += 1
                self.signal(f"GUARD  BTC {mv:+.2f}bp/{self.guard_window * 1e3:.0f}ms >= {self.guard_bps:g}bp: "
                            f"pull ETH SOL BNB for {self.cooldown * 1e3:.0f}ms")
            for a in ALTS:
                self.pause_until[a] = now + self.cooldown
                self._pull(a)
        self._requote(sym, now)

    def on_timer(self, now):
        for sym in self.quotes:     # re-quote symbols that came out of a guard pause
            self._requote(sym, now)

    def _pull(self, sym):
        for side in ("B", "S"):
            cur = self.live.pop((sym, side), None)
            if cur and cur[0] in self.open:
                self.cancel(cur[0])

    def _requote(self, sym, now):
        if self.pause_until.get(sym, 0) > now:
            return
        q = self.quotes[sym]
        mid, tick = q["mid"], config.SYMBOLS[sym]["tick"]
        inv = self.pos[sym] * mid
        skew = max(-1.0, min(1.0, inv / self.max_inv)) * self.skew_bps
        fair = mid * (1 - skew * 1e-4)
        half = self.edge * (q["a"] - q["b"]) / 2
        self.fair[sym] = (fair, half / mid * 1e4, skew)
        want = {"B": min(self.round_px(sym, fair - half, "B"), q["a"] - tick),
                "S": max(self.round_px(sym, fair + half, "S"), q["b"] + tick)}
        if inv > self.max_inv:
            want.pop("B")
        if inv < -self.max_inv:
            want.pop("S")
        for side in ("B", "S"):
            cur = self.live.get((sym, side))
            alive = cur is not None and cur[0] in self.open
            if side not in want:
                if alive:
                    self.cancel(cur[0])
                self.live.pop((sym, side), None)
                continue
            if alive and abs(want[side] / cur[1] - 1) * 1e4 < self.requote_bps:
                continue                                   # current quote is still good enough
            if alive:
                self.cancel(cur[0])
                self.requotes[sym] = self.requotes.get(sym, 0) + 1
            self.why = f"{'requote' if alive else 'quote'} fair {fair:.6g} skew {skew:+.2f}bp"
            cid = self.order(sym, side, self.notional / mid, want[side])
            self.live[(sym, side)] = (cid, want[side])

    def reset(self):
        self.live.clear()

    def detail(self):
        now = time.time()
        out = {}
        for sym in self.quotes:
            f = self.fair.get(sym)
            qb, qa = self.live.get((sym, "B")), self.live.get((sym, "S"))
            out[sym] = {"fair": f and f[0], "half_bp": f and round(f[1], 3), "skew_bp": f and round(f[2], 3),
                        "inv_usd": round(self.pos[sym] * self.mid(sym)),
                        "guard_ms": max(0, round((self.pause_until.get(sym, 0) - now) * 1e3)),
                        "bid": qb[1] if qb and qb[0] in self.open else None,
                        "ask": qa[1] if qa and qa[0] in self.open else None,
                        "requotes": self.requotes.get(sym, 0)}
        return {"syms": out, "max_inv": self.max_inv, "requote_bps": self.requote_bps}

    def state(self):
        now = time.time()
        return {"live_quotes": sum(1 for c, _ in self.live.values() if c in self.open),
                "guard_trips": self.guard_trips,
                "paused": ",".join(s[:3] for s, t in self.pause_until.items() if t > now) or "-",
                "inventory_usd": round(sum(q * (self.mid(s) or 0) for s, q in self.pos.items()))}


class LatencyArb(Agent):
    """Lead-lag arbitrage. BTC moves first; ETH/SOL/BNB follow ~150-400 ms later. When BTC moves more
    than `trigger_bps` within `window` seconds, buy/sell each alt immediately (IOC) at the stale price,
    then exit once the alt has caught up (or after max_hold). Only worth it if the expected move
    (beta * BTC move) beats the round-trip cost: spread + 2 taker fees."""
    name, kind, strategy = "hft_latarb", "hft", "lead-lag latency arb"
    desc = "BTC moves -> trade the lagging alts before their quotes update"
    timer_s = 0.02
    PARAMS = {"trigger_bps": (0.5, 10.0, "BTC move that fires the arb, bp"),
              "window": (0.05, 1.0, "look-back for the BTC move, s"),
              "max_hold": (0.1, 3.0, "give up and exit after, s"),
              "notional": (5_000, 100_000, "size per alt, USD")}

    def __init__(self, notional=40_000, trigger_bps=2.0, window=0.15, max_hold=0.8, catchup=0.7):
        super().__init__()
        self.notional, self.trigger_bps, self.window = notional, trigger_bps, window
        self.max_hold, self.catchup = max_hold, catchup
        self.trades = {}          # alt -> dict(side, t, mid0, exp_bps)
        self.signals = self.entries = 0
        self.last_sig = None      # (time, BTC move) of the last trigger
        self.last_cap = {}        # alt -> captured bp of the last trade
        self.captured = deque(maxlen=200)   # realised mid move captured per trade, bps

    def on_quote(self, sym, q):
        if sym != config.LEADER:
            return self._check_exit(sym, time.time())
        mv = self.move_bps(sym, self.window)
        if abs(mv) < self.trigger_bps:
            return
        self.signals += 1
        self.last_sig = (time.time(), mv)
        notes = []
        for alt in ALTS:
            aq = self.quotes.get(alt)
            if aq is None or alt in self.trades or self.open_orders(alt):
                notes.append(f"{alt[:3]} busy")
                continue
            exp = config.SYMBOLS[alt]["beta"] * mv
            cost = (aq["a"] - aq["b"]) / aq["mid"] * 1e4 + 2 * config.TAKER_FEE_BPS
            if abs(exp) < cost + 0.5:
                notes.append(f"{alt[:3]} skip exp {exp:+.1f} < cost {cost:.1f}+0.5")
                continue
            notes.append(f"{alt[:3]} {'BUY' if exp > 0 else 'SELL'} exp {exp:+.1f} cost {cost:.1f}")
            self.why = f"entry: exp {exp:+.2f}bp vs cost {cost:.2f}bp"
            side = "B" if exp > 0 else "S"
            px = aq["a"] * 1.0001 if side == "B" else aq["b"] * 0.9999   # marketable, 1 bp protection
            self.order(alt, side, self.notional / aq["mid"], self.round_px(alt, px, "S" if side == "B" else "B"),
                       tif="IOC")
            self.trades[alt] = dict(side=side, t=time.time(), mid0=aq["mid"], exp_bps=exp)
            self.entries += 1
        self.signal(f"TRIGGER BTC {mv:+.2f}bp/{self.window * 1e3:.0f}ms | " + " | ".join(notes))

    def on_timer(self, now):
        for alt in list(self.trades):
            self._check_exit(alt, now)

    def _check_exit(self, alt, now):
        tr = self.trades.get(alt)
        if tr is None or self.open_orders(alt):
            return
        if abs(self.pos[alt]) < 1e-12:          # IOC missed (or already closed): forget it
            if now - tr["t"] > 0.05:
                del self.trades[alt]
            return
        moved = (self.mid(alt) / tr["mid0"] - 1) * 1e4
        caught = moved / tr["exp_bps"]
        if caught >= self.catchup or now - tr["t"] >= self.max_hold:
            reason = f"caught up {caught:.0%}" if caught >= self.catchup else f"timeout {self.max_hold:g}s ({caught:.0%})"
            self.why = "exit: " + reason
            self.market(alt, "S" if self.pos[alt] > 0 else "B", abs(self.pos[alt]))
            cap = moved if tr["side"] == "B" else -moved
            self.captured.append(cap)
            self.last_cap[alt] = round(cap, 2)
            self.signal(f"EXIT   {alt} {reason}, held {(now - tr['t']) * 1e3:.0f}ms, captured {cap:+.2f}bp")
            del self.trades[alt]

    def reset(self):
        self.trades.clear()

    def detail(self):
        now = time.time()
        mv = self.move_bps(config.LEADER, self.window)
        alts = {}
        for alt in ALTS:
            aq = self.quotes.get(alt)
            if not aq:
                continue
            beta = config.SYMBOLS[alt]["beta"]
            cost = (aq["a"] - aq["b"]) / aq["mid"] * 1e4 + 2 * config.TAKER_FEE_BPS
            tr = self.trades.get(alt)
            hold = None
            if tr:
                moved = (aq["mid"] / tr["mid0"] - 1) * 1e4
                hold = {"side": tr["side"], "age_ms": round((now - tr["t"]) * 1e3),
                        "exp_bps": round(tr["exp_bps"], 2), "caught": round(moved / tr["exp_bps"], 3)}
            alts[alt] = {"beta": beta, "lag_ms": config.SYMBOLS[alt].get("lag_ms"), "exp_bps": round(beta * mv, 3),
                         "cost_bps": round(cost, 3), "hold": hold, "last_cap": self.last_cap.get(alt)}
        c = list(self.captured)
        return {"btc_move_bps": round(mv, 3), "window_ms": round(self.window * 1e3),
                "last_trigger_ago_ms": round((now - self.last_sig[0]) * 1e3) if self.last_sig else None,
                "alts": alts, "hit_rate": round(sum(x > 0 for x in c) / len(c), 3) if c else None,
                "captures": [round(x, 2) for x in c[-40:]]}

    def state(self):
        c = list(self.captured)
        return {"signals": self.signals, "entries": self.entries, "open": len(self.trades),
                "avg_capture_bps": round(sum(c) / len(c), 2) if c else None, "trigger_bps": self.trigger_bps}


class StatArb(Agent):
    """Pairs trading. For each alt, regress log(alt) on log(BTC) over a rolling 60 s window
    (hedge ratio beta), spread = log(alt) - beta*log(BTC), z = standardised spread. If z > entry the
    alt is rich: sell alt, buy beta-weighted BTC. Exit when z comes back near 0."""
    name, kind, strategy = "hft_statarb", "hft", "stat arb (pairs)"
    desc = "Rolling-OLS spread alt vs BTC, enter |z|>2, exit |z|<0.3"
    timer_s = 0.1
    PARAMS = {"z_in": (1.0, 4.0, "enter when |z| above"),
              "z_out": (0.0, 1.0, "exit when |z| below"),
              "notional": (5_000, 100_000, "alt leg size, USD")}

    def __init__(self, notional=50_000, window=600, min_obs=200, z_in=2.0, z_out=0.3):
        super().__init__()
        self.notional, self.min_obs, self.z_in, self.z_out = notional, min_obs, z_in, z_out
        self.samples = {s: deque(maxlen=window) for s in config.SYMBOLS}
        self.legs = {}            # alt -> (alt_qty, btc_qty) signed
        self.z = {}
        self.beta = {}
        self.round_trips = 0
        self.spread_sd = {}       # alt -> spread std dev, bp

    def on_timer(self, now):
        if any(self.mid(s) is None for s in config.SYMBOLS):
            return
        for s in config.SYMBOLS:
            self.samples[s].append(np.log(self.mid(s)))
        b = np.array(self.samples[config.LEADER])
        if len(b) < self.min_obs:
            return
        for alt in ALTS:
            a = np.array(self.samples[alt])
            vb = b.var()
            if vb <= 0:
                continue
            beta = np.cov(a, b, bias=True)[0, 1] / vb
            spread = a - beta * b
            sd = spread.std()
            if sd <= 0:
                continue
            z = (spread[-1] - spread.mean()) / sd
            self.z[alt], self.beta[alt] = round(float(z), 2), round(float(beta), 3)
            self.spread_sd[alt] = float(sd) * 1e4
            self._trade(alt, z, beta)

    def _trade(self, alt, z, beta):
        if alt in self.legs:
            if abs(z) < self.z_out:
                qa, qb = self.legs.pop(alt)
                self.why = f"pair exit {alt[:3]} z={z:+.2f}"
                self.market(alt, "S" if qa > 0 else "B", abs(qa))
                self.why = f"pair exit hedge leg"
                self.market(config.LEADER, "S" if qb > 0 else "B", abs(qb))
                self.round_trips += 1
                self.signal(f"EXIT   {alt[:3]}/BTC z={z:+.2f} inside {self.z_out:g}: close both legs")
            return
        if abs(z) < self.z_in:
            return
        sgn = -1 if z > 0 else 1                      # z>0: alt rich -> sell alt, buy BTC
        qa = sgn * self.notional / self.mid(alt)
        qb = -sgn * beta * self.notional / self.mid(config.LEADER)
        self.why = f"pair entry {alt[:3]} z={z:+.2f}"
        self.market(alt, "B" if qa > 0 else "S", abs(qa))
        self.why = f"hedge leg beta={beta:.3f}"
        self.market(config.LEADER, "B" if qb > 0 else "S", abs(qb))
        self.legs[alt] = (qa, qb)
        self.signal(f"ENTRY  {alt[:3]}/BTC z={z:+.2f} beyond {self.z_in:g}: {'SELL' if qa < 0 else 'BUY'} "
                    f"{alt[:3]}, {'BUY' if qb > 0 else 'SELL'} {abs(qb):.4f} BTC (beta {beta:.3f})")

    def reset(self):
        self.legs.clear()

    def detail(self):
        b = self.samples[config.LEADER]
        pairs = {}
        for alt in ALTS:
            leg = self.legs.get(alt)
            pairs[alt] = {"beta": self.beta.get(alt), "z": self.z.get(alt), "sd_bp": round(self.spread_sd.get(alt, 0), 3)
                          if alt in self.spread_sd else None,
                          "leg_alt": round(leg[0], 6) if leg else 0, "leg_btc": round(leg[1], 6) if leg else 0}
        return {"pairs": pairs, "obs": len(b), "min_obs": self.min_obs, "window": b.maxlen,
                "z_in": self.z_in, "z_out": self.z_out}

    def state(self):
        st = {f"z_{a[:3]}": self.z.get(a) for a in ALTS}
        st.update({f"beta_{a[:3]}": self.beta.get(a) for a in ALTS})
        st.update(open_pairs=len(self.legs), round_trips=self.round_trips)
        return st


AGENTS = [MarketMaker, LatencyArb, StatArb]
