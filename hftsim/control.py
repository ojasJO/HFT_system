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
import json

import zmq

from hftsim import config


class Listener:
    def __init__(self, ctx, name):
        self.name = name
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
                out.append(json.loads(body))
            except ValueError:
                pass

    def done(self, cmd, msg):
        """Record that a command was applied (or refused): msg is shown on the dashboard."""
        self.ack = {"id": cmd.get("id", 0), "msg": msg, "n": self.ack["n"] + 1}
        print(f"[{self.name}] ctl {cmd.get('cmd')} -> {msg}", flush=True)
