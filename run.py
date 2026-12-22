"""Launch the simulation, each component as its own process, and check that it is working.

    python run.py                    # everything on this machine; one console per node, own tab each
    python run.py --role colo        # this laptop is the data centre (feed, exchange, HFTs); it prints
                                     #   the command to run on the client laptop
    python run.py --role clients --colo <ip> --key <key>   # this laptop is the relay + retail clients
    python run.py --all-in-one       # a single console with a session list instead
    python run.py --no-dashboard     # simulation only
    python run.py --only ctlbus feed ui-feed   # just some components

About 20 s after starting it runs a health check (python -m hftsim.health) and prints whether
ticks are flowing through every hop and every agent is trading. A component that crashes is
restarted (see main()).

Every node gets its own console process (ui-<node>, a Streamlit server on its own port, see
config.CONSOLE_PORTS), so each browser tab is the screen of one machine and they don't slow each
other down. Logs go to logs/<component>.log. Ctrl+C stops everything.
To split across laptops, run the individual modules with HFT_FEED_HOST / HFT_RELAY_HOST /
HFT_EXCH_HOST / HFT_CTRL_HOST pointing at the right machines (see README).
"""
import argparse
import math
import os
import secrets
import socket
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
    c["ui-race"] = ([PY, "-m", "hftsim.race"], {})
    if all_in_one:
        c["ui"] = (streamlit(config.ALL_IN_ONE_PORT), {})
    else:
        for node, port in config.CONSOLE_PORTS.items():
            c[f"ui-{node}"] = (streamlit(port), {"HFT_CONSOLE": node})
    return c


# which components run on which machine of a two-laptop deployment
COLO = ["ctlbus", "exchange", "feed", "hft_mm", "hft_latarb", "hft_statarb",
        "ui-noc", "ui-feed", "ui-exchange", "ui-hft_mm", "ui-hft_latarb", "ui-hft_statarb", "ui-research", "ui-race"]
CLIENTS = ["relay", "retail_momo", "retail_dips", "inst_twap", "retail_arb",
           "ui-relay", "ui-retail_momo", "ui-retail_dips", "ui-inst_twap"]
ROLE_CHECK = {"all": (["feed", "relay", "exchange"], None),
              "colo": (["feed", "exchange"], ["hft_mm", "hft_latarb", "hft_statarb"]),
              "clients": (["relay", "exchange"], ["retail_momo", "retail_dips", "inst_twap", "retail_arb"])}


def lan_ip():
    """This machine's address on the local network (the interface the default route uses).
    A UDP connect sends nothing, it only makes the OS pick the outgoing interface."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def role_env(a):
    """Environment for every component of this machine's role (they read it in hftsim/config.py)."""
    if a.role == "all":
        return {}
    key = a.key or os.environ.get("HFT_CONTROL_KEY") or (secrets.token_hex(16) if a.role == "colo" else None)
    if not key:
        sys.exit("--role clients needs the control key printed by the colo laptop: --key <key>")
    env = {"HFT_BIND": "0.0.0.0", "HFT_CONTROL_KEY": key}
    if a.role == "clients":
        if not a.colo:
            sys.exit("--role clients needs the colo laptop's address: --colo <ip>")
        env.update(HFT_FEED_HOST=a.colo, HFT_EXCH_HOST=a.colo, HFT_CTRL_HOST=a.colo, HFT_RELAY_HOST="127.0.0.1")
    elif a.clients:
        env["HFT_RELAY_HOST"] = a.clients          # lets the noc / research consoles see the relay too
    return env


def health(nodes, agents, window=15):
    cmd = [PY, "-m", "hftsim.health", "--window", str(window), "--nodes", *nodes]
    if agents:
        cmd += ["--expect", *agents]
    return subprocess.run(cmd, cwd=config.ROOT).returncode == 0


def url(name):
    port = {"ui": config.ALL_IN_ONE_PORT, "ui-race": config.RACE_PORT}.get(name) or config.CONSOLE_PORTS[name[3:]]
    return f"http://localhost:{port}"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--speed", type=float, default=1.0)
    ap.add_argument("--no-dashboard", action="store_true")
    ap.add_argument("--all-in-one", action="store_true", help="one console with a session list")
    ap.add_argument("--no-browser", action="store_true", help="don't open browser tabs")
    ap.add_argument("--only", nargs="*", help="subset of components to start")
    ap.add_argument("--no-restart", action="store_true", help="don't restart components that crash")
    ap.add_argument("--role", choices=["all", "colo", "clients"], default="all",
                    help="which machine of a two-laptop deployment this is (default: everything here)")
    ap.add_argument("--colo", help="clients role: the colo laptop's IP address")
    ap.add_argument("--clients", help="colo role, optional: the client laptop's IP (so the noc sees the relay)")
    ap.add_argument("--key", help="control key shared by both laptops (the colo role makes one if missing)")
    ap.add_argument("--no-check", action="store_true", help="skip the health check after starting")
    a = ap.parse_args()

    env = role_env(a)
    os.environ.update(env)                          # children inherit it
    comps = components(a.speed, a.all_in_one)
    role_names = {"all": list(comps), "colo": COLO, "clients": CLIENTS}[a.role]
    names = a.only or [n for n in role_names if not (a.no_dashboard and n.startswith("ui"))]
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
    # control bus, exchange and relay first so nobody misses the start of the feed; consoles last, and the
    # race page after them so its tab ends up in front
    order = lambda n: (4 if n == "ui-race" else 3 if n.startswith("ui") else {"ctlbus": -1, "exchange": 0, "relay": 1, "feed": 2.5}.get(n, 2))
    def launch(n, mode="w"):
        cmd, env = comps[n]
        with open(config.LOG_DIR / f"{n}.log", mode) as log:
            procs[n] = subprocess.Popen(cmd, cwd=config.ROOT, stdout=log, stderr=subprocess.STDOUT,
                                        env={**os.environ, **env})
        started[n] = time.time()

    started, backoff, due = {}, {}, {}
    try:
        for n in sorted(names, key=order):
            launch(n)
            print(f"started {n:<15} pid {procs[n].pid:<6} {url(n) if n.startswith('ui') else ''}")
            time.sleep(0.15 if n.startswith("ui") else 0.3)
        uis = [n for n in procs if n.startswith("ui")]
        if uis and not a.no_browser:
            print("\nopening one browser tab per console ...")
            time.sleep(5)   # give the streamlit servers a moment to start listening
            for i, n in enumerate(uis):
                webbrowser.open(url(n), new=1 if i == 0 else 2)   # first one in a new window, the rest as tabs
                time.sleep(0.4)
        if a.role == "colo":
            print(f"\nthis is the colo laptop ({lan_ip()}). On the client laptop run:\n\n"
                  f"    python run.py --role clients --colo {lan_ip()} --key {env['HFT_CONTROL_KEY']}\n\n"
                  f"(both laptops on the same network; allow Python through the firewall for ports "
                  f"{config.FEED_PORT}-{config.CTRL_OUT_PORT})")
        nodes, agents = ROLE_CHECK[a.role]
        if not a.no_check and not a.only:
            time.sleep(20)
            print()
            health(nodes, agents)
        print("Ctrl+C to stop\n")
        # supervise: a component that dies is started again (1 s, 2 s, 4 s ... up to 30 s apart; the
        # delay resets once it has stayed up for a minute). The others keep running meanwhile, and
        # reconnect to it by themselves (ZeroMQ reconnects, agents log in again).
        while True:
            time.sleep(0.5)
            now = time.time()
            for n, p in list(procs.items()):
                if p.poll() is None:
                    if now - started[n] > 60:
                        backoff.pop(n, None)
                    continue
                if n not in due:
                    wait = 0.0 if a.no_restart else backoff.get(n, 1.0)
                    print(f"{time.strftime('%H:%M:%S')} !! {n} exited with code {p.returncode} (logs/{n}.log)"
                          + ("" if a.no_restart else f", restarting in {wait:g} s"), flush=True)
                    due[n] = None if a.no_restart else now + wait
                    backoff[n] = min(30.0, backoff.get(n, 1.0) * 2)
                if due[n] is not None and now >= due[n]:
                    del due[n]
                    launch(n, "a")
                    print(f"{time.strftime('%H:%M:%S')} restarted {n} pid {procs[n].pid}", flush=True)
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
