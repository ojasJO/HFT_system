"""Control bus: how the operator console (dashboard) steers the running nodes.

A small broker (hftsim/ctlbus.py) sits in the middle: every console connects a PUB socket to its
input (CTRL_PORT), every node (feed, relay, exchange, each agent) connects a SUB socket to its output
(CTRL_OUT_PORT) and subscribes to two topics: `CTL.<its own name>` and `CTL.ALL`.
A command is a small JSON dict:  {"id": n, "cmd": "pause", "args": {...}, "t": sent, "by": console}

Nodes never answer on this socket. Instead they echo the id of the last command they applied
(plus a short message) inside the status they already publish (STAT / TEL / heartbeat), so the
dashboard can show "applied" next to each command it sent. Keeping it one-way means a node keeps
running exactly the same whether or not a dashboard is attached.
"""
import hashlib
import hmac
import json
import os
import time
from collections import deque

import zmq

from hftsim import config


def control_key():
    key = os.environ.get("HFT_CONTROL_KEY", "").encode()
    local = {"127.0.0.1", "localhost", "::1"}
    if not key and (config.BIND_HOST not in local or config.CTRL_HOST not in local):
        raise ValueError("Set HFT_CONTROL_KEY on every host for LAN control")
    return key


def signature(topic, msg, key):
    fields = {k: v for k, v in msg.items() if k != "signature"}
    body = json.dumps([topic, fields], sort_keys=True, separators=(",", ":")).encode()
    return hmac.new(key, body, hashlib.sha256).hexdigest()


def valid_command(topic, msg, key):
    if not isinstance(msg, dict) or not isinstance(msg.get("id"), (str, int)):
        return False
    stamp = msg.get("t")
    if not isinstance(stamp, (int, float)) or not abs(time.time() - stamp) <= 30:
        return False
    if not isinstance(msg.get("cmd"), str) or not isinstance(msg.get("args", {}), dict):
        return False
    tag = msg.get("signature", "")
    return not key or (isinstance(tag, str) and tag.isascii() and hmac.compare_digest(tag, signature(topic, msg, key)))


class Listener:
    def __init__(self, ctx, name):
        self.name = name
        self.key = control_key()
        self.history = deque(maxlen=60)
        self.seen = {}
        self.sock = ctx.socket(zmq.SUB)
        self.sock.setsockopt(zmq.LINGER, 0)
        self.sock.connect(config.ctrl_out_addr())
        for t in (f"CTL.{name}", "CTL.ALL"):
            self.sock.setsockopt_string(zmq.SUBSCRIBE, t)
        self.ack = {"id": 0, "msg": "", "n": 0}     # echoed back in the node's status

    def poll(self):
        """Non-blocking: return every command waiting on the socket (usually none)."""
        out = []
        while True:
            try:
                topic, body = self.sock.recv_multipart(zmq.NOBLOCK)
            except zmq.Again:
                return out
            try:
                msg = json.loads(body)
                topic = topic.decode()
                if topic not in (f"CTL.{self.name}", "CTL.ALL") or not valid_command(topic, msg, self.key):
                    continue
                now = time.time()
                self.seen = {cid: expiry for cid, expiry in self.seen.items() if expiry >= now}
                if msg["id"] not in self.seen:
                    self.seen[msg["id"]] = msg["t"] + 30
                    out.append(msg)
            except ValueError:
                pass

    def done(self, cmd, msg, applied=True):
        """Record that a command was applied (or refused): msg is shown on the dashboard."""
        receipt = {"id": cmd["id"], "msg": msg, "status": "applied" if applied else "refused"}
        self.history.append(receipt)
        self.ack = {**receipt, "n": self.ack["n"] + 1, "history": list(self.history)}
        print(f"[{self.name}] ctl {cmd.get('cmd')} -> {msg}", flush=True)
