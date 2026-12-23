"""The race page without the system behind it: races recorded earlier, served as plain files.

    python -m hftsim.demo record        # needs run.py running and no race page open; takes about 17 minutes
    python -m hftsim.demo build site    # the page plus the recording, ready for any static file server

`record` puts the slow bot at each distance in turn and keeps every race the race server reports, in
the order they happened, until there are enough. Nothing is picked by hand. `build` copies the live
page's own files and tells the page (data-races on <html>) to read the recording instead of /stream.
GitHub Pages serves the result (.github/workflows/demo.yml), so this file needs nothing installed.
"""
import argparse
import json
import shutil
import time
import urllib.request
from pathlib import Path

from hftsim import config

WEB = config.ROOT / "dashboard" / "race"
RECORDING = "races.json"
LIVE = f"http://localhost:{config.RACE_PORT}"
DISTANCES = [0, 35, 80, 125, 250]     # ms each way, the named places on the page's slider
RACES = 20                            # per distance
FLUSH_S = 6                           # by then every race from before the move has been reported


# ---------------------------------------------------------------- record
def messages():
    """What the race server tells a browser, as it happens."""
    with urllib.request.urlopen(LIVE + "/stream", timeout=15) as stream:
        for line in stream:
            if line.startswith(b"data: "):
                yield json.loads(line[6:])


def move_slow_bot(ms):
    body = json.dumps({"ms": ms}).encode()
    urllib.request.urlopen(urllib.request.Request(LIVE + "/distance", body, {"Content-Type": "application/json"}),
                           timeout=5).close()


def take(stream, ms, count, clock=time.time):
    """The next `count` races with the slow bot `ms` away, and how many the race server left out meanwhile."""
    moved = skipped_before = None
    races, skipped = [], 0
    for m in stream:
        if m["type"] == "status" and m["ready"]:
            if moved is None and max(abs(m[k] - ms) for k in ("prices_ms", "orders_ms")) < 0.5:   # 0 shows as 0.01
                moved = clock()
            elif moved is not None and skipped_before is None and clock() - moved >= FLUSH_S:
                skipped_before = m["skipped"]
            if skipped_before is not None:
                skipped = m["skipped"] - skipped_before
                if len(races) == count:
                    return {"ms": ms, "left_out": skipped, "races": races}
        elif m["type"] == "race" and skipped_before is not None and len(races) < count:
            races.append({**m["race"], "n": len(races) + 1})
            print(f"  {ms} ms: race {len(races)} of {count}, slow bot measured at {m['race']['each_way']} ms", flush=True)
    raise ConnectionError("the race server stopped talking")


def record(path, count):
    stream, out = messages(), []
    for ms in DISTANCES:
        move_slow_bot(ms)
        out.append(take(stream, ms, count))
    move_slow_bot(35)
    path.write_text(json.dumps({"recorded": time.strftime("%Y-%m-%d"), "distances": out}, separators=(",", ":")),
                    encoding="utf-8", newline="\n")
    print(f"wrote {path} ({path.stat().st_size // 1000} kB)")


# ---------------------------------------------------------------- build
def build(site):
    shutil.copytree(WEB, site, dirs_exist_ok=True)
    page = (site / "index.html").read_text(encoding="utf-8")
    demo = page.replace("<html ", f'<html data-races="{RECORDING}" ', 1)
    if demo == page:
        raise ValueError("index.html has no <html ...> tag to mark")
    (site / "index.html").write_text(demo, encoding="utf-8", newline="\n")
    print(f"built {site}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="what", required=True)
    rec = sub.add_parser("record", help="record races from the running system")
    rec.add_argument("--races", type=int, default=RACES, help="how many per distance")
    sub.add_parser("build", help="put the demo together").add_argument("site", type=Path)
    a = ap.parse_args()
    if a.what == "record":
        record(WEB / RECORDING, a.races)
    else:
        build(a.site)


if __name__ == "__main__":
    main()
