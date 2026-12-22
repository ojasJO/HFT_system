"""Central configuration. Override hosts with env vars to spread components over several laptops."""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
def market_data_dir():
    pointer = DATA_DIR / "active-recording"
    if pointer.exists():
        name = pointer.read_text(encoding="utf-8").strip()
        if not name.startswith("capture-") or Path(name).name != name:
            raise ValueError("Invalid active recording directory")
        return DATA_DIR / name
    return DATA_DIR


LOG_DIR = ROOT / "logs"

FEED_HOST = os.environ.get("HFT_FEED_HOST", "127.0.0.1")
RELAY_HOST = os.environ.get("HFT_RELAY_HOST", "127.0.0.1")
EXCH_HOST = os.environ.get("HFT_EXCH_HOST", "127.0.0.1")
CTRL_HOST = os.environ.get("HFT_CTRL_HOST", "127.0.0.1")     # where the control bus broker runs
# Interface the servers listen on. Loopback by default: the whole "network" lives on this one
# laptop. Set HFT_BIND=0.0.0.0 to accept connections from other laptops.
BIND_HOST = os.environ.get("HFT_BIND", "127.0.0.1")

FEED_PORT = 5555       # PUB  market data (colocated)
RELAY_PORT = 5556      # PUB  market data after the WAN hop
ORDER_PORT = 5557      # ROUTER orders / exec reports
TEL_PORT = 5558        # PUB  telemetry + fills
CTRL_PORT = int(os.environ.get("HFT_CTRL_PORT", 5560))  # control bus in:  consoles publish commands here
CTRL_OUT_PORT = CTRL_PORT + 1                              # control bus out: nodes subscribe here

# One operator console (Streamlit server) per machine of the simulated network, each on its own port,
# so every node's screen runs in its own process like it would on its own computer.
CONSOLE_PORTS = {"noc": 8501, "feed": 8502, "relay": 8503, "exchange": 8504, "hft_mm": 8505,
                 "hft_latarb": 8506, "hft_statarb": 8507, "retail_momo": 8508, "retail_dips": 8509,
                 "inst_twap": 8510, "research": 8511}
ALL_IN_ONE_PORT = 8500
RACE_PORT = 8512         # the race page (hftsim/race.py)


def bind(port):
    return f"tcp://{BIND_HOST}:{port}"


def ctrl_addr():
    return f"tcp://{CTRL_HOST}:{CTRL_PORT}"


def ctrl_out_addr():
    return f"tcp://{CTRL_HOST}:{CTRL_OUT_PORT}"


def feed_addr():
    return f"tcp://{FEED_HOST}:{FEED_PORT}"


def relay_addr():
    return f"tcp://{RELAY_HOST}:{RELAY_PORT}"


def order_addr():
    return f"tcp://{EXCH_HOST}:{ORDER_PORT}"


def tel_addr():
    return f"tcp://{EXCH_HOST}:{TEL_PORT}"


# symbol -> (start price, tick size, beta to BTC, lead-lag ms, idiosyncratic vol multiplier)
SYMBOLS = {
    "BTCUSDT": dict(px=60000.0, tick=0.1, beta=1.0, lag_ms=0, idio=0.0),
    "ETHUSDT": dict(px=3000.0, tick=0.01, beta=1.15, lag_ms=250, idio=0.35),
    "SOLUSDT": dict(px=150.0, tick=0.001, beta=1.40, lag_ms=400, idio=0.50),
    "BNBUSDT": dict(px=600.0, tick=0.01, beta=0.80, lag_ms=150, idio=0.40),
}
LEADER = "BTCUSDT"

# One-way gateway latency (ms) applied by the exchange, by tier: (mean, jitter)
GATEWAY_LATENCY_MS = {"hft": (0.1, 0.05), "retail": (30.0, 10.0)}
# The relay hop (retail market data path)
RELAY_DELAY_MS = 40.0
RELAY_JITTER_MS = 15.0
RELAY_DROP = 0.001

TAKER_FEE_BPS = 1.0
MAKER_REBATE_BPS = 0.2
MAX_POS_NOTIONAL = 250_000.0   # per agent per symbol, USD

MARKOUT_HORIZONS = {"100ms": 0.1, "1s": 1.0, "5s": 5.0, "30s": 30.0}
TEL_INTERVAL_S = 0.5
