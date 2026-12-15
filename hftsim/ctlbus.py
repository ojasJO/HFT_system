"""Control bus broker: lets any number of operator consoles steer any node.

Consoles publish to CTRL_PORT. The broker verifies signed LAN commands before forwarding
them on CTRL_OUT_PORT. Nodes validate and deduplicate commands before applying them.

    python -m hftsim.ctlbus
"""
import json

import zmq

from hftsim import config, control


def main():
    key = control.control_key()
    ctx = zmq.Context()
    front = ctx.socket(zmq.SUB)           # consoles publish commands into this
    front.subscribe(b"CTL.")
    front.bind(config.bind(config.CTRL_PORT))
    back = ctx.socket(zmq.PUB)            # nodes (and consoles, for the audit trail) subscribe here
    back.bind(config.bind(config.CTRL_OUT_PORT))
    print(f"ctlbus: consoles -> :{config.CTRL_PORT}, nodes <- :{config.CTRL_OUT_PORT}", flush=True)
    while True:
        frames = front.recv_multipart()
        if len(frames) != 2:
            continue
        topic, body = frames
        try:
            if control.valid_command(topic.decode(), json.loads(body), key):
                back.send_multipart(frames)
        except (UnicodeError, ValueError):
            continue


if __name__ == "__main__":
    main()
