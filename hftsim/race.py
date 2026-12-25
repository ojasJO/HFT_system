"""The race: who gets to a price jump first?

Two bots run the same strategy (LatencyArb) with the same settings. hft_latarb sits next to the
exchange; retail_arb is far away: its prices come through the relay and its orders take the slow
gateway. When BTC jumps, the other coins follow a moment later, and both bots try to buy or sell them
at the old price. This process watches that happen and serves a page that plays it back slowly.

Nothing here is simulated for the page. A race is put together from stamps the system already has:

  feed        when BTC jumped, and when each coin caught up      (Q.* messages, `tf`)
  each bot    when it saw the jump and when it sent its order    (its order journal, in TEL)
  exchange    when the order reached the matcher and what it got (its order trace, in TEL)

Recorder turns those into races and does no I/O (tests drive it directly). Server owns the sockets.

    python -m hftsim.race          # http://localhost:8512
"""
import json
import os
import queue
import threading
import time
import uuid
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import zmq

from hftsim import config, control, wire

FAST, SLOW = "hft_latarb", "retail_arb"
BOTS = (FAST, SLOW)
ALTS = [s for s in config.SYMBOLS if s != config.LEADER]

MS = 1_000_000                # ns
JUMP_BPS = 6.0                # BTC move that starts a race ...
JUMP_LOOKBACK = 50 * MS       # ... within this long
BEFORE, AFTER = 60 * MS, 700 * MS         # price history shown around the jump
QUIET = 1200 * MS             # no second race this soon after one started
SETTLE, GIVE_UP = 1800 * MS, 5000 * MS    # collect a race once both bots are flat again, or give up waiting
SHOCK_BP = 12.0
MAX_EACH_WAY_MS = 250.0
WEB = config.ROOT / "dashboard" / "race"


def as_of(path, t):
    """Last (t, bid, ask) at or before t, or None."""
    for q in reversed(path):
        if q[0] <= t:
            return q
    return None


def mid(q):
    return (q[1] + q[2]) / 2


class Recorder:
    def __init__(self):
        self.quotes = {s: deque(maxlen=4000) for s in config.SYMBOLS}     # (tf, bid, ask)
        self.orders = {b: {} for b in BOTS}       # order number -> what we know about it
        self.pending = []                         # t0 of races still being run
        self.last_t0 = 0
        self.n = self.skipped = 0

    # ------------------------------------------------------------------ inputs
    def on_quote(self, m):
        path = self.quotes.get(m["s"])
        if path is None:
            return
        path.append((m["tf"], m["b"], m["a"]))
        if m["s"] != config.LEADER or m["tf"] - self.last_t0 < QUIET:
            return
        before = as_of(path, m["tf"] - JUMP_LOOKBACK)
        if before and abs(mid(path[-1]) / mid(before) - 1) * 1e4 >= JUMP_BPS:
            self.last_t0 = m["tf"]
            self.pending.append(m["tf"])

    def on_tel(self, tel):
        """Join each bot's own record of its orders with the exchange's, on the order number."""
        arrived = {}
        for tr in tel["exchange"]["trace"]:
            if tr["who"] in BOTS:
                arrived[tr["who"], tr["cid"].split("-")[-1]] = tr
        for bot in BOTS:
            eng = (tel["agents"].get(bot) or {}).get("eng") or {}
            known = self.orders[bot]
            for num, sym, side, qty, px, tif, why, tx, md_us, think_us, _, res, avg, filled, *_ in eng.get("journal", []):
                o = known.setdefault(num, {})
                if o.get("tx") != tx:             # new order (or the bot restarted and counts from 1 again)
                    o.clear()
                o.update(sym=sym, side=side, qty=qty, entry=why.startswith("entry"), tx=tx, res=res,
                         avg=avg, filled=filled or 0.0)
                if md_us is not None and think_us is not None:
                    o["rx"] = tx - round(think_us * 1e3)
                    o["trig"] = o["rx"] - round(md_us * 1e3)
            for num, o in known.items():
                tr = arrived.get((bot, num))
                if tr and tr["wire_ms"] is not None and abs(tr["t"] - tr["wire_ms"] * MS - o["tx"]) < 5 * MS:
                    o["at"] = tr["t"]
            for num in sorted(known, key=lambda k: known[k]["tx"])[:-200]:
                del known[num]

    # ------------------------------------------------------------------ races
    def finished(self, now):
        """Races that are over, oldest first."""
        out = []
        for t0 in list(self.pending):
            if now - t0 < SETTLE:
                continue
            race = self.build(t0)
            if not race["settled"] and now - t0 < GIVE_UP:
                continue
            self.pending.remove(t0)
            if race["clean"] and any(r for b in race["bots"].values() for r in b.values()):
                self.n += 1
                race["n"] = self.n
                out.append(race)
            else:
                self.skipped += 1         # BTC jumped again before the coins had followed, or nobody ran
        return out

    def build(self, t0):
        btc = self.quotes[config.LEADER]
        jump = self.move(btc, t0, JUMP_LOOKBACK * 2)
        # one jump only: BTC has to stay near its new level, or "when did the coin catch up" means nothing
        level = jump["path"][-1][1] if jump else 0
        clean = jump is not None and abs(level) >= JUMP_BPS / 2 and not any(
            abs(bp - jump["to"]) > JUMP_BPS for ms, bp in jump["path"] if 100 <= ms)
        bots = {b: {s: self.run(b, s, t0) for s in ALTS} for b in BOTS}
        runs = [r for b in bots.values() for r in b.values() if r]
        return {"t0": t0, "clean": clean, "jump_bp": round(jump["to"], 2) if jump else None,
                "settled": all(r["filled"] == 0 and r["over"] or r["net"] is not None for r in runs),
                "leader": jump and jump["path"],
                "coins": {s: self.coin(s, t0, jump["to"] if jump else 0) for s in ALTS}, "bots": bots}

    def move(self, path, t0, settle):
        """A price around the jump, in bp from just before it: [[ms, bp], ...], and where it got to."""
        base = as_of(path, t0 - JUMP_LOOKBACK) if path is self.quotes[config.LEADER] else as_of(path, t0)
        if base is None:
            return None
        bp = lambda q: round((mid(q) / mid(base) - 1) * 1e4, 2)
        pts = [[round((q[0] - t0) / MS, 2), bp(q)] for q in path if t0 - BEFORE <= q[0] <= t0 + AFTER]
        return {"path": pts, "to": bp(as_of(path, t0 + settle))}

    def coin(self, sym, t0, jump_bp):
        m = self.move(self.quotes[sym], t0, AFTER)
        if m is None:
            return None
        # caught up = the first moment it has made half of the move it ends up making
        caught = None
        if m["to"] * jump_bp > 0 and abs(m["to"]) >= 2:
            caught = next((ms for ms, bp in m["path"] if ms > 0 and bp / m["to"] >= 0.5), None)
        return {**m, "caught_ms": caught}

    def run(self, bot, sym, t0):
        """What one bot did about one coin in this race, or None if it sent nothing."""
        orders = sorted((o for o in self.orders[bot].values() if o["sym"] == sym), key=lambda o: o["tx"])
        entry = next((o for o in orders if o["entry"] and abs(o.get("trig", 0) - t0) <= 150 * MS), None)
        if entry is None:
            return None
        since = lambda k: round((entry[k] - t0) / MS, 3) if k in entry else None
        out = {"side": entry["side"], "saw": since("rx"), "sent": since("tx"), "at": since("at"),
               "filled": entry["filled"], "px": entry["avg"], "over": entry["res"] not in ("SENT", "PARTIAL"),
               "fill_bp": None, "net": None}
        if not entry["filled"]:
            return out
        base = as_of(self.quotes[sym], t0)
        out["fill_bp"] = round((entry["avg"] / mid(base) - 1) * 1e4, 2) if base else None
        # money: sold minus bought once the position is closed again, less the taker fee on both trades
        sign, left = (1 if entry["side"] == "B" else -1), entry["filled"]
        cash = -sign * entry["filled"] * entry["avg"]
        fees = entry["filled"] * entry["avg"]
        for o in orders:
            if o["tx"] <= entry["tx"]:
                continue
            if o["entry"] or left <= 1e-7:
                break
            if o["filled"]:
                left -= o["filled"]
                cash += sign * o["filled"] * o["avg"]
                fees += o["filled"] * o["avg"]
        if left <= 1e-7:
            out["net"] = round(cash - fees * config.TAKER_FEE_BPS * 1e-4, 2)
        return out


class Server:
    """Sockets on one side (feed, relay status, telemetry, control bus), browsers on the other."""

    def __init__(self):
        self.rec = Recorder()
        self.key = control.control_key()
        self.races = deque(maxlen=150)
        self.status = {"type": "status", "ready": False}
        self.clients = set()
        self.lock = threading.Lock()
        self.commands = queue.Queue()        # browsers' threads put, the ZeroMQ thread sends
        self.feed_stat = self.relay_stat = self.tel = None
        self.seen = {"feed": 0.0, "relay": 0.0, "tel": 0.0}

    # ------------------------------------------------------------------ browsers
    def join(self):
        q = queue.Queue(maxsize=400)
        with self.lock:
            self.clients.add(q)
            q.put_nowait({"type": "hello", "races": list(self.races), "status": self.status})
        return q

    def leave(self, q):
        with self.lock:
            self.clients.discard(q)

    def tell(self, msg):
        with self.lock:
            if msg["type"] == "race":
                self.races.append(msg["race"])
            else:
                self.status = msg
            for q in list(self.clients):
                try:
                    q.put_nowait(msg)
                except queue.Full:           # a browser that stopped reading: drop it, it reconnects
                    self.clients.discard(q)

    def jump(self):
        """Make BTC jump. Alternates up and down so the prices don't wander off."""
        off = ((self.feed_stat or {}).get("offset_bp") or {}).get(config.LEADER, 0)
        self.commands.put(("feed", "shock", {"bp": -SHOCK_BP if off > 0 else SHOCK_BP}))

    def distance(self, ms):
        """Move the slow bot: `ms` each way, for its prices (relay) and for its orders (gateway)."""
        ms = min(MAX_EACH_WAY_MS, max(0.0, float(ms)))
        self.commands.put(("relay", "link", {"delay_ms": ms, "jitter_ms": min(config.RELAY_JITTER_MS, ms / 4)}))
        self.commands.put(("exchange", "gateway", {"tier": "retail", "ms": ms}))

    # ------------------------------------------------------------------ the market
    def make_status(self, now):
        up = {k: now - t < 3 for k, t in self.seen.items()}
        # the relay's status is only needed to show its delay (the colo laptop may not be able to see it)
        out = {"type": "status", "ready": up["feed"] and up["tel"], "down": [k for k, v in up.items() if not v],
               "paused": bool((self.feed_stat or {}).get("paused")), "skipped": self.rec.skipped, "bots": {}}
        if self.tel:
            out["prices_ms"] = self.relay_stat["delay_ms"] if self.relay_stat else None
            out["orders_ms"] = self.tel["exchange"]["gw_ms"]["retail"][0]
            for b in BOTS:
                a = self.tel["agents"].get(b) or {}
                ctl = a.get("ctl") or {}
                out["bots"][b] = {"up": bool(a.get("connected")) and not a.get("killed") and not ctl.get("paused"),
                                  "pnl": a.get("pnl")}
        return out

    def watch(self):
        ctx = zmq.Context()
        socks = {wire.sub_socket(ctx, config.feed_addr(), ("Q.", "STAT.FEED")): "feed",
                 wire.sub_socket(ctx, config.relay_addr(), ("STAT.RELAY",)): "relay",
                 wire.sub_socket(ctx, config.tel_addr(), ("TEL",)): "tel"}
        ctl = ctx.socket(zmq.PUB)
        ctl.setsockopt(zmq.LINGER, 0)
        ctl.connect(config.ctrl_addr())
        poller = zmq.Poller()
        for s in socks:
            poller.register(s, zmq.POLLIN)
        next_status = 0.0
        while True:
            for s, _ in poller.poll(50):
                while True:
                    try:
                        topic, m = wire.recv_pub(s, zmq.NOBLOCK)
                    except zmq.Again:
                        break
                    self.seen[socks[s]] = time.time()
                    if topic.startswith("Q."):
                        self.rec.on_quote(m)
                    elif topic == "STAT.FEED":
                        self.feed_stat = m
                    elif topic == "STAT.RELAY":
                        self.relay_stat = m
                    else:
                        self.tel = m
                        self.rec.on_tel(m)
            while not self.commands.empty():
                target, cmd, args = self.commands.get()
                msg = {"id": uuid.uuid4().hex, "cmd": cmd, "args": args, "t": time.time(), "by": "race"}
                if self.key:
                    msg["signature"] = control.signature(f"CTL.{target}", msg, self.key)
                wire.pub(ctl, f"CTL.{target}", msg)
            for race in self.rec.finished(wire.now_ns()):
                # how far away the slow bot was: half of what the trip there and back took it
                trips = [r["at"] - (r["sent"] - r["saw"]) for r in race["bots"][SLOW].values() if r and r["at"]]
                race["each_way"] = round(min(trips) / 2, 1) if trips else None
                self.tell({"type": "race", "race": race})
            now = time.time()
            if now >= next_status:
                next_status = now + 0.5
                self.tell(self.make_status(now))


FILES = {"/": ("index.html", "text/html; charset=utf-8"), "/race.css": ("race.css", "text/css; charset=utf-8"),
         "/race.js": ("race.js", "text/javascript; charset=utf-8"),
         "/live.js": ("live.js", "text/javascript; charset=utf-8"),
         **{f"/barlow-{w}.woff2": (f"barlow-{w}.woff2", "font/woff2") for w in (400, 600, 700)}}


def handler(server):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        def reply(self, code, body=b"", kind="application/json"):
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write(body)

        def local(self):
            """Only pages opened as localhost may talk to us (stops other websites reaching in)."""
            name = (self.headers.get("Host") or "").rsplit(":", 1)[0]
            return name in ("localhost", "127.0.0.1")

        def do_GET(self):
            if not self.local():
                return self.reply(403)
            if self.path == "/stream":
                return self.stream()
            if self.path not in FILES:
                return self.reply(404)
            name, kind = FILES[self.path]
            self.reply(200, (WEB / name).read_bytes(), kind)

        def stream(self):
            """Server-sent events: one long response, a JSON message per line."""
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            q = server.join()
            try:
                while True:
                    self.wfile.write(b"data: " + wire.dumps(q.get(timeout=10)) + b"\n\n")
                    self.wfile.flush()
            except (OSError, queue.Empty):
                pass
            finally:
                server.leave(q)

        def do_POST(self):
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                n = -1
            if not 0 <= n <= 1000:
                self.close_connection = True
                return self.reply(400)
            # read the body even if we refuse: closing with unread data can cut the connection before
            # the answer gets through
            raw = self.rfile.read(n)
            # a JSON content type can't be sent from another site without asking first, and we never say yes
            if not self.local() or self.headers.get("Content-Type") != "application/json":
                return self.reply(403)
            try:
                body = json.loads(raw or b"{}")
                if self.path == "/jump":
                    server.jump()
                elif self.path == "/distance":
                    ms = float(body["ms"])
                    if ms != ms:
                        raise ValueError("not a number")
                    server.distance(ms)
                else:
                    return self.reply(404)
            except (ValueError, KeyError, TypeError):
                return self.reply(400)
            self.reply(200, b"{}")
    return Handler


def main():
    server = Server()
    host = os.environ.get("HFT_UI_BIND", "127.0.0.1")
    httpd = ThreadingHTTPServer((host, config.RACE_PORT), handler(server))
    httpd.daemon_threads = True
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    print(f"[race] http://localhost:{config.RACE_PORT}", flush=True)
    server.watch()          # main thread: if this dies the process dies, and run.py starts it again


if __name__ == "__main__":
    main()
