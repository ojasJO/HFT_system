"""Launch the whole simulation on one machine, each component as its own process.

    python run.py                    # everything; one console per node, each opened in its own tab
    python run.py --all-in-one       # a single console with a session list instead
    python run.py --no-dashboard     # simulation only
    python run.py --only ctlbus feed ui-feed   # just some components (e.g. this laptop is the feed box)

Every node gets its own console process (ui-<node>, a Streamlit server on its own port, see
config.CONSOLE_PORTS), so each browser tab is the screen of one machine and they don't slow each
other down. Logs go to logs/<component>.log. Ctrl+C stops everything.
To split across laptops, run the individual modules with HFT_FEED_HOST / HFT_RELAY_HOST /
HFT_EXCH_HOST / HFT_CTRL_HOST pointing at the right machines (see README).
"""
import argparse
import math
import os
import subprocess
import sys
import time
import webbrowser

from hftsim import config
from hftsim.agents.__main__ import REGISTRY

PY = sys.executable


def streamlit(port):
    return [PY, "-m", "streamlit", "run", "dashboard/app.py", "--server.headless", "true",
            "--server.port", str(port), "--server.address", os.environ.get("HFT_UI_BIND", "127.0.0.1"),
            "--server.fileWatcherType", "none", "--server.runOnSave", "false"]


def components(speed, all_in_one=False):
    """name -> (command, extra env)"""
    c = {"ctlbus": [PY, "-m", "hftsim.ctlbus"],
         "feed": [PY, "-m", "hftsim.feed", "--loop", "--speed", str(speed)],
         "relay": [PY, "-m", "hftsim.relay"],
         "exchange": [PY, "-m", "hftsim.exchange"]}
    for name in REGISTRY:
        c[name] = [PY, "-m", "hftsim.agents", name]
    c = {k: (v, {}) for k, v in c.items()}
    if all_in_one:
        c["ui"] = (streamlit(config.ALL_IN_ONE_PORT), {})
    else:
        for node, port in config.CONSOLE_PORTS.items():
            c[f"ui-{node}"] = (streamlit(port), {"HFT_CONSOLE": node})
    return c


def url(name):
    port = config.ALL_IN_ONE_PORT if name == "ui" else config.CONSOLE_PORTS[name[3:]]
    return f"http://localhost:{port}"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--speed", type=float, default=1.0)
    ap.add_argument("--no-dashboard", action="store_true")
    ap.add_argument("--all-in-one", action="store_true", help="one console with a session list")
    ap.add_argument("--no-browser", action="store_true", help="don't open browser tabs")
    ap.add_argument("--only", nargs="*", help="subset of components to start")
    a = ap.parse_args()

    comps = components(a.speed, a.all_in_one)
    names = a.only or [n for n in comps if not (a.no_dashboard and n.startswith("ui"))]
    if set(names) - comps.keys() or len(names) != len(set(names)):
        ap.error("--only requires unique known component names")
    if "feed" in names:
        if not math.isfinite(a.speed) or a.speed <= 0:
            ap.error("--speed must be finite and positive")
        directory = config.market_data_dir()
        files = [directory / n for n in ("quotes.csv", "trades.csv")]
        if not any(f.exists() for f in files) and directory == config.DATA_DIR:
            subprocess.run([PY, "-m", "hftsim.datagen"], check=True, cwd=config.ROOT)
        elif not all(f.is_file() for f in files):
            ap.error(f"Incomplete market data in {directory}. Both quotes.csv and trades.csv are required.")
    config.LOG_DIR.mkdir(exist_ok=True)
    procs = {}
    # control bus, exchange and relay first so nobody misses the start of the feed; consoles last
    order = lambda n: (3 if n.startswith("ui") else {"ctlbus": -1, "exchange": 0, "relay": 1, "feed": 2.5}.get(n, 2))
    try:
        for n in sorted(names, key=order):
            cmd, env = comps[n]
            with open(config.LOG_DIR / f"{n}.log", "w") as log:
                procs[n] = subprocess.Popen(cmd, cwd=config.ROOT, stdout=log, stderr=subprocess.STDOUT,
                                            env={**os.environ, **env})
            print(f"started {n:<15} pid {procs[n].pid:<6} {url(n) if n.startswith('ui') else ''}")
            time.sleep(0.15 if n.startswith("ui") else 0.3)
        uis = [n for n in procs if n.startswith("ui")]
        if uis and not a.no_browser:
            print("\nopening one browser tab per console ...")
            time.sleep(5)   # give the streamlit servers a moment to start listening
            for i, n in enumerate(uis):
                webbrowser.open(url(n), new=1 if i == 0 else 2)   # first one in a new window, the rest as tabs
                time.sleep(0.4)
        print("Ctrl+C to stop\n")
        reported = set()
        while True:
            time.sleep(1)
            for n, p in procs.items():
                if p.poll() is not None and n not in reported:
                    reported.add(n)
                    print(f"!! {n} exited with code {p.returncode} (see logs/{n}.log)")
    except KeyboardInterrupt:
        pass
    finally:
        for p in procs.values():
            stop(p)
        print("stopped")


def stop(p):
    """On Windows a venv's python.exe is a small launcher that starts the real interpreter as a child,
    so terminating just the launcher would leave the real process running: kill the whole tree."""
    if p.poll() is not None:
        return
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True)
    else:
        p.terminate()


if __name__ == "__main__":
    main()
