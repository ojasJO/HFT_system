"""Relay node: the "other laptop". Subscribes to the feed and re-publishes it to remote (retail)
clients, simulating a WAN hop with delay, jitter and packet loss. Order is preserved per message
release time; the link stays FIFO, so jitter delays messages but never reorders them.

Two ways to make the WAN:
  simulated (default)   messages wait in a heap here for delay + jitter; loss = message dropped
  real (--netem-net)    the relay forwards immediately and the kernel does it: `tc netem` on the
                        network interface facing the clients (needs Linux + NET_ADMIN, see
                        docker-compose.yml). Loss is then real packet loss, which TCP hides by
                        retransmitting, so the clients see latency spikes instead of missing messages.

Operator controls (control bus, topic CTL.relay):
  link {delay_ms, jitter_ms, drop}   change the WAN conditions live
  outage {s}                         link down for s seconds: everything arriving is lost
  flush                              throw away everything currently in flight
"""
import argparse
import ipaddress
import os
import heapq
import random
import subprocess
import time
from collections import deque

import zmq

from hftsim import config, control, wire


def iface_in(net):
    """Name of this machine's network interface with an address inside `net` (e.g. 172.31.2.0/24)."""
    net = ipaddress.ip_network(net)
    out = subprocess.run(["ip", "-o", "-4", "addr", "show"], capture_output=True, text=True, check=True).stdout
    for line in out.splitlines():            # "3: eth1    inet 172.31.2.5/24 brd ..."
        f = line.split()
        if ipaddress.ip_interface(f[3]).ip in net:
            return f[1].split("@")[0]
    raise RuntimeError(f"no interface in {net}")


class Netem:
    """Real link conditions on one interface, set with `tc qdisc replace ... netem`."""

    def __init__(self, dev):
        self.dev = dev

    def apply(self, delay_ms, jitter_ms, loss):
        cmd = ["tc", "qdisc", "replace", "dev", self.dev, "root", "netem", "delay", f"{delay_ms:g}ms"]
        if jitter_ms > 0:       # tc refuses a distribution without jitter
            cmd += [f"{jitter_ms:g}ms", "distribution", "normal"]
        cmd += ["loss", f"{loss * 100:g}%"]
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode:
            raise RuntimeError(f"tc failed: {r.stderr.strip()}")


class Relay:
    def __init__(self, delay_ms, jitter_ms, drop, netem=None):
        self.delay_ms, self.jitter_ms, self.drop = delay_ms, jitter_ms, drop
        self.netem = netem
        self.link_until = 0.0                   # netem mode: when an outage ends and the link comes back
        self.ctx = zmq.Context()
        self.sub = wire.sub_socket(self.ctx, config.feed_addr(), ("Q.", "T.", "STAT.FEED"))
        self.pub = self.ctx.socket(zmq.PUB)
        self.pub.setsockopt(zmq.SNDHWM, 100000)
        self.pub.bind(config.bind(config.RELAY_PORT))
        self.ctl = control.Listener(self.ctx, "relay")
        self.heap, self.n, self.last_release = [], 0, 0.0
        self.fwd = self.dropped = self.received = 0
        self.outage_until = 0.0
        self.outage_lost = 0
        self.held = deque(maxlen=2000)          # actual time each message spent inside the relay, ms
        self.tape = deque(maxlen=25)            # last forwarded messages
        self.lost = deque(maxlen=15)            # (seq, symbol, reason) of recently dropped messages

    def on_cmd(self, c):
        cmd, a = c.get("cmd"), c.get("args") or {}
        applied = True
        if cmd == "link":
            self.delay_ms = max(0.0, float(a.get("delay_ms", self.delay_ms)))
            self.jitter_ms = max(0.0, float(a.get("jitter_ms", self.jitter_ms)))
            self.drop = min(0.5, max(0.0, float(a.get("drop", self.drop))))
            if self.netem:
                try:
                    self.netem.apply(self.delay_ms, self.jitter_ms, self.drop)
                except RuntimeError as e:      # keep forwarding; tell the operator instead of dying
                    return self.ctl.done(c, str(e), applied=False)
            msg = f"link {self.delay_ms:g}±{self.jitter_ms:g} ms, loss {self.drop:.2%}" + (" (netem)" if self.netem else "")
        elif cmd == "outage":
            s = min(30.0, max(0.5, float(a.get("s", 3))))
            self.outage_until = time.perf_counter() + s
            if self.netem:      # every packet lost until the timer in run() restores the link
                self.netem.apply(self.delay_ms, self.jitter_ms, 1.0)
                self.link_until = self.outage_until
            msg = f"link DOWN for {s:g} s"
        elif cmd == "flush":
            msg = f"flushed {len(self.heap)} in-flight messages"
            self.dropped += len(self.heap)
            self.heap.clear()
        else:
            applied = False
            msg = f"ignored '{cmd}'"
        self.ctl.done(c, msg, applied=applied)

    def on_feed(self, topic, body):
        self.received += 1
        stat = topic.startswith(b"STAT")
        down = time.perf_counter() < self.outage_until
        if self.netem:          # the kernel delays / loses packets on the way out, forward right away
            down = False
        elif not stat and (down or random.random() < self.drop):
            self.dropped += 1
            self.outage_lost += down
            m = wire.json.loads(body)
            self.lost.append((m["seq"], m["s"], "outage" if down else "random loss"))
            return
        d = 0.0 if self.netem else max(0.0, random.gauss(self.delay_ms, self.jitter_ms / 2)) / 1000
        # a single network link is FIFO (like TCP): jitter can bunch messages up, never reorder them
        release = max(time.perf_counter() + d, self.last_release)
        self.last_release = release
        self.n += 1
        heapq.heappush(self.heap, (release, self.n, time.perf_counter(), topic, body))

    def release_due(self):
        now = time.perf_counter()
        sent = 0
        while self.heap and self.heap[0][0] <= now:
            _, _, t_in, topic, body = heapq.heappop(self.heap)
            msg = wire.json.loads(body)
            msg["tr"] = wire.now_ns()
            self.pub.send_multipart([topic, wire.dumps(msg)])
            self.fwd += 1
            sent += 1
            if not topic.startswith(b"STAT"):
                held = (now - t_in) * 1000
                self.held.append(held)
                self.tape.append({**msg, "held_ms": round(held, 1)})
        return sent

    def status(self, rate):
        down = max(0.0, self.outage_until - time.perf_counter())
        return {"src": "relay", "pid": os.getpid(), "fwd": self.fwd, "dropped": self.dropped, "received": self.received,
                "rate": round(rate, 1), "delay_ms": self.delay_ms, "jitter_ms": self.jitter_ms, "drop": self.drop,
                "queue": len(self.heap), "outage_s": round(down, 1), "outage_lost": self.outage_lost,
                "netem": self.netem.dev if self.netem else None,
                "held_ms": [wire.pctl(self.held, .5), wire.pctl(self.held, .99)],
                "tape": list(self.tape)[-15:], "lost": list(self.lost), "ack": self.ctl.ack, "t": wire.now_ns()}

    def run(self):
        print(f"[relay] {config.feed_addr()} -> {config.bind(config.RELAY_PORT)} delay={self.delay_ms}"
              f"±{self.jitter_ms}ms drop={self.drop}", flush=True)
        poller = zmq.Poller()
        poller.register(self.sub, zmq.POLLIN)
        rate_cnt, stat_next, rate_t = 0, time.time(), time.time()
        while True:
            for c in self.ctl.poll():
                self.on_cmd(c)
            timeout = 20
            if self.heap:
                timeout = min(timeout, max(0, (self.heap[0][0] - time.perf_counter()) * 1000))
            if poller.poll(timeout):
                while True:
                    try:
                        topic, body = self.sub.recv_multipart(zmq.NOBLOCK)
                    except zmq.Again:
                        break
                    self.on_feed(topic, body)
            rate_cnt += self.release_due()
            if self.link_until and time.perf_counter() >= self.link_until:
                self.link_until = 0.0
                self.netem.apply(self.delay_ms, self.jitter_ms, self.drop)
            if time.time() >= stat_next:
                t = time.time()
                rate = rate_cnt / max(1e-9, t - rate_t)
                rate_cnt, rate_t, stat_next = 0, t, t + 0.5
                wire.pub(self.pub, "STAT.RELAY", self.status(rate))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--delay-ms", type=float, default=config.RELAY_DELAY_MS)
    ap.add_argument("--jitter-ms", type=float, default=config.RELAY_JITTER_MS)
    ap.add_argument("--drop", type=float, default=config.RELAY_DROP, help="drop probability per message")
    ap.add_argument("--netem-net", help="use real tc netem on the interface in this subnet (Linux, NET_ADMIN)")
    a = ap.parse_args()
    netem = None
    if a.netem_net:
        netem = Netem(iface_in(a.netem_net))
        netem.apply(a.delay_ms, a.jitter_ms, a.drop)
        print(f"[relay] netem on {netem.dev}", flush=True)
    Relay(a.delay_ms, a.jitter_ms, a.drop, netem).run()


if __name__ == "__main__":
    main()
