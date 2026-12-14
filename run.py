"""Launch the whole simulation on one machine, each component as its own process.

    python run.py                    # everything + dashboard
    python run.py --no-dashboard
    python run.py --only feed relay  # just some components (e.g. this laptop is the feed box)

Logs go to logs/<component>.log. Ctrl+C stops everything.
To split across laptops, run the individual modules with HFT_FEED_HOST / HFT_RELAY_HOST /
HFT_EXCH_HOST pointing at the right machines (see README).
"""
import argparse
import subprocess
import sys
import time
import webbrowser

from hftsim import config
from hftsim.agents.__main__ import REGISTRY

PY = sys.executable


def components(speed):
    c = {"feed": [PY, "-m", "hftsim.feed", "--loop", "--speed", str(speed)],
         "relay": [PY, "-m", "hftsim.relay"],
         "exchange": [PY, "-m", "hftsim.exchange"]}
    for name in REGISTRY:
        c[name] = [PY, "-m", "hftsim.agents", name]
    c["dashboard"] = [PY, "-m", "streamlit", "run", "dashboard/app.py", "--server.headless", "true",
                      "--server.port", "8501", "--server.address", config.BIND_HOST]
    return c


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--speed", type=float, default=1.0)
    ap.add_argument("--no-dashboard", action="store_true")
    ap.add_argument("--only", nargs="*", help="subset of components to start")
    a = ap.parse_args()

    if not (config.DATA_DIR / "quotes.csv").exists():
        print("no data yet -> generating synthetic market")
        subprocess.run([PY, "-m", "hftsim.datagen"], check=True, cwd=config.ROOT)

    comps = components(a.speed)
    names = a.only or [n for n in comps if not (a.no_dashboard and n == "dashboard")]
    config.LOG_DIR.mkdir(exist_ok=True)
    procs = {}
    # exchange and relay first so nobody misses the start of the feed
    for n in sorted(names, key=lambda n: {"exchange": 0, "relay": 1, "feed": 3}.get(n, 2)):
        log = open(config.LOG_DIR / f"{n}.log", "w")
        procs[n] = subprocess.Popen(comps[n], cwd=config.ROOT, stdout=log, stderr=subprocess.STDOUT)
        print(f"started {n:<12} pid {procs[n].pid}")
        time.sleep(0.3)
    if "dashboard" in procs:
        print("\ndashboard: http://localhost:8501  (opening in your browser)")
        time.sleep(4)   # give streamlit a moment to start listening
        webbrowser.open("http://localhost:8501")
    print("Ctrl+C to stop\n")
    reported = set()
    try:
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
