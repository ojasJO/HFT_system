"""Experiments on the backtest: how much does speed matter, and to whom?

Two sweeps, each over several seeds (every seed = a different synthetic market + different retail
decisions + different network jitter; the same seed is the same run every time):

  A  retail market-data delay (the relay hop):    0, 10, 40, 100, 250 ms
  B  HFT order-gateway latency (colocation):      0.1 ... 400 ms

Seeds are paired: at every setting the same seeds run, so "change vs baseline" columns compare the
same market and the same retail decisions with only the latency changed (much less noise than
comparing averages).

Writes research/results.json, research/tables.md and research/latency_sweeps.png.

    python research/experiments.py              # ~2-3 min on a multi-core machine
    python research/experiments.py --seeds 4 --minutes 2
"""
import argparse
import json
import math
import statistics
import sys
from multiprocessing import Pool
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from hftsim import config                     # noqa: E402
from hftsim.backtest import Scenario, run     # noqa: E402

RELAY_MS = [0, 10, 40, 100, 250]
HFT_GW_MS = [0.1, 1, 5, 20, 50, 100, 200, 400]
RETAIL = ["retail_momo", "retail_dips", "inst_twap"]
JITTER_RATIO = config.RELAY_JITTER_MS / config.RELAY_DELAY_MS


def job(args):
    sweep, x, seed, minutes = args
    if sweep == "relay":
        sc = Scenario(seed=seed, minutes=minutes, relay_ms=x, relay_jitter_ms=x * JITTER_RATIO)
    else:
        sc = Scenario(seed=seed, minutes=minutes, hft_gw_ms=x)
    r = run(sc)
    return sweep, x, seed, summarize(r)


def bps(agents, names, h):
    p = sum(agents[n]["markout_raw"][h][0] for n in names if n in agents)
    no = sum(agents[n]["markout_raw"][h][1] for n in names if n in agents)
    return p / no * 1e4 if no else float("nan")


def summarize(r):
    a = r["agents"]
    return {
        "retail_pnl": sum(a[n]["pnl"] for n in RETAIL),
        "retail_mo_1s": bps(a, RETAIL, "1s"),
        "retail_mo_5s": bps(a, RETAIL, "5s"),
        "retail_vol": sum(a[n]["volume"] for n in RETAIL),
        "latarb_pnl": a["hft_latarb"]["pnl"],
        "latarb_fills": a["hft_latarb"]["n_fills"],
        "latarb_mo_1s": bps(a, ["hft_latarb"], "1s"),
        "mm_pnl": a["hft_mm"]["pnl"],
        "mm_mo_1s": bps(a, ["hft_mm"], "1s"),
        "mm_vol": a["hft_mm"]["volume"],
        "statarb_pnl": a["hft_statarb"]["pnl"],
        "fingerprint": r["fingerprint"],
    }


def agg(rows, key):
    v = [r[key] for r in rows if not math.isnan(r[key])]
    m = statistics.fmean(v)
    se = statistics.stdev(v) / math.sqrt(len(v)) if len(v) > 1 else 0.0
    return m, se


def paired(res, sweep, xs, key):
    """Mean and standard error of (value at x - value at the first x), seed by seed."""
    base = {r["seed"]: r[key] for r in res[sweep][str(xs[0])]}
    out = {}
    for x in xs:
        d = [r[key] - base[r["seed"]] for r in res[sweep][str(x)]]
        out[x] = (statistics.fmean(d), statistics.stdev(d) / math.sqrt(len(d)) if len(d) > 1 else 0.0)
    return out


def table(res, sweep, xs, xlabel, cols):
    head = f"| {xlabel} | " + " | ".join(c[1] for c in cols) + " |"
    out = [head, "|" + "---:|" * (len(cols) + 1)]
    for x in xs:
        rows = res[sweep][str(x)]
        cells = []
        for key, _, fmt in cols:
            if key.startswith("d:"):
                m, se = paired(res, sweep, xs, key[2:])[x]
            else:
                m, se = agg(rows, key)
            cells.append(f"{fmt.format(m)} ± {fmt.format(se)}")
        out.append(f"| {x:g} | " + " | ".join(cells) + " |")
    return "\n".join(out)


def plot(res, minutes, seeds):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    def line(ax, sweep, xs, key, label, color):
        ms = [agg(res[sweep][str(x)], key) for x in xs]
        ax.errorbar(xs, [m for m, _ in ms], yerr=[se for _, se in ms], marker="o", capsize=3, label=label, color=color)

    fig, axes = plt.subplots(1, 2, figsize=(11, 4))
    ax = axes[0]
    line(ax, "relay", RELAY_MS, "retail_mo_1s", "retail, 1 s after fill", "#c0392b")
    line(ax, "relay", RELAY_MS, "retail_mo_5s", "retail, 5 s after fill", "#e67e22")
    ax.axhline(0, color="#888", lw=0.8)
    ax.set_xscale("symlog", linthresh=10)
    ax.set_xlim(-1, 320)
    ax.set_xlabel("retail market-data delay (ms)")
    ax.set_ylabel("markout (bps of notional)")
    ax.set_title("A. Retail data delay: no measurable effect on retail fills")
    ax.legend(frameon=False)
    ax = axes[1]
    line(ax, "gw", HFT_GW_MS, "latarb_pnl", "latency arb", "#2c3e50")
    line(ax, "gw", HFT_GW_MS, "mm_pnl", "market maker", "#16a085")
    ax.axhline(0, color="#888", lw=0.8)
    ax.set_xscale("log")
    ax.set_xlabel("HFT order-gateway latency, one way (ms)")
    ax.set_ylabel(f"P&L per {minutes:g} min (USD)")
    ax.set_title("B. HFT order latency: the market maker breaks first")
    ax.legend(frameon=False)
    fig.text(0.5, -0.02, f"mean ± standard error over {seeds} seeds, {minutes:g} simulated minutes each",
             ha="center", fontsize=9, color="#555")
    fig.tight_layout()
    fig.savefig(HERE / "latency_sweeps.png", dpi=140, bbox_inches="tight")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--seeds", type=int, default=8)
    ap.add_argument("--minutes", type=float, default=5.0)
    ap.add_argument("--workers", type=int, default=12)
    a = ap.parse_args()
    jobs = [("relay", x, s, a.minutes) for x in RELAY_MS for s in range(1, a.seeds + 1)]
    jobs += [("gw", x, s, a.minutes) for x in HFT_GW_MS for s in range(1, a.seeds + 1)]
    res = {"relay": {}, "gw": {}}
    with Pool(a.workers) as pool:
        for i, (sweep, x, seed, s) in enumerate(pool.imap_unordered(job, jobs), 1):
            res[sweep].setdefault(str(x), []).append({"seed": seed, **s})
            print(f"\r{i}/{len(jobs)} runs", end="", flush=True)
    print()
    for sweep in res.values():
        for rows in sweep.values():
            rows.sort(key=lambda r: r["seed"])
    (HERE / "results.json").write_text(json.dumps({"seeds": a.seeds, "minutes": a.minutes, "results": res}, indent=1))
    plot(res, a.minutes, a.seeds)

    tables = []
    tables.append("A. retail market-data delay\n\n" + table(res, "relay", RELAY_MS, "relay delay (ms)", [
        ("retail_mo_1s", "retail markout 1 s (bps)", "{:+.2f}"),
        ("retail_mo_5s", "retail markout 5 s (bps)", "{:+.2f}"),
        ("retail_pnl", "retail P&L ($)", "{:,.0f}"),
        ("latarb_pnl", "latency arb P&L ($)", "{:,.0f}"),
        ("mm_pnl", "market maker P&L ($)", "{:,.0f}"),
        ("d:retail_mo_1s", "retail 1 s markout vs 0 ms, paired (bps)", "{:+.2f}")]))
    tables.append("B. HFT gateway latency\n\n" + table(res, "gw", HFT_GW_MS, "HFT gateway (ms)", [
        ("latarb_pnl", "latency arb P&L ($)", "{:,.0f}"),
        ("latarb_fills", "latency arb fills", "{:,.0f}"),
        ("latarb_mo_1s", "latency arb markout 1 s (bps)", "{:+.2f}"),
        ("mm_pnl", "market maker P&L ($)", "{:,.0f}"),
        ("mm_mo_1s", "market maker markout 1 s (bps)", "{:+.2f}"),
        ("d:mm_pnl", "market maker P&L vs 0.1 ms, paired ($)", "{:+,.0f}")]))
    text = "\n\n".join(tables) + "\n"
    (HERE / "tables.md").write_text(text, encoding="utf-8")
    print(text.encode("ascii", "replace").decode())


if __name__ == "__main__":
    main()
