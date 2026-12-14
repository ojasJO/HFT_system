"""Control bus broker: lets any number of operator consoles steer any node.

Consoles connect a PUB socket to CTRL_PORT (XSUB side), nodes connect a SUB socket to CTRL_OUT_PORT
(XPUB side), and zmq.proxy forwards every message (and every subscription, the other way). Nobody
has to know how many consoles exist or where they run: on a real deployment each machine's console
connects to this broker, wherever HFT_CTRL_HOST says it lives.

    python -m hftsim.ctlbus
"""
import zmq

from hftsim import config


def main():
    ctx = zmq.Context()
    front = ctx.socket(zmq.XSUB)           # consoles publish commands into this
    front.bind(config.bind(config.CTRL_PORT))
    back = ctx.socket(zmq.XPUB)            # nodes (and consoles, for the audit trail) subscribe here
    back.bind(config.bind(config.CTRL_OUT_PORT))
    print(f"ctlbus: consoles -> :{config.CTRL_PORT}, nodes <- :{config.CTRL_OUT_PORT}", flush=True)
    zmq.proxy(front, back)


if __name__ == "__main__":
    main()
