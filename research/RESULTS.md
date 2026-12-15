# Results: who does latency matter to?

Every number here comes from `research/experiments.py` running the backtest (`hftsim/backtest.py`):
the real exchange and agent code, in one process, on a simulated clock. A run is fully determined by
its seed (market path, retail decisions, network jitter), so each setting below ran the **same 8
seeds**, 5 simulated minutes each, and "paired" columns compare the same seed with only the latency
changed. ± is one standard error over the 8 seeds.

```powershell
.venv\Scripts\python -m pip install -r requirements-dev.txt
.venv\Scripts\python research\experiments.py      # ~3 min on 12 cores; writes results.json, tables.md, the chart
```

![latency sweeps](latency_sweeps.png)

## B. HFT order-gateway latency (colocation)

One-way latency between the HFT boxes and the exchange's matching engine. Market data to the HFTs
stays at 0.3 ms; only the order path changes. 0.1 ms is the live system's default (colocated).

| HFT gateway (ms) | latency arb P&L ($) | latency arb fills | latency arb markout 1 s (bps) | market maker P&L ($) | market maker markout 1 s (bps) | market maker P&L vs 0.1 ms, paired ($) |
|---:|---:|---:|---:|---:|---:|---:|
| 0.1 | 4,653 ± 370 | 371 ± 25 | +4.99 ± 0.16 | 1,226 ± 327 | +0.17 ± 0.06 | 0 |
| 1 | 4,671 ± 371 | 381 ± 25 | +5.00 ± 0.17 | 645 ± 281 | -0.03 ± 0.07 | -581 ± 113 |
| 5 | 4,673 ± 363 | 375 ± 24 | +5.05 ± 0.16 | 828 ± 278 | +0.03 ± 0.06 | -398 ± 159 |
| 20 | 4,600 ± 353 | 362 ± 26 | +5.03 ± 0.12 | -1,032 ± 333 | -0.36 ± 0.05 | -2,258 ± 273 |
| 50 | 4,236 ± 324 | 330 ± 21 | +5.07 ± 0.15 | -8,832 ± 337 | -0.82 ± 0.04 | -10,058 ± 446 |
| 100 | 3,603 ± 265 | 264 ± 18 | +5.20 ± 0.16 | -19,575 ± 564 | -1.04 ± 0.04 | -20,802 ± 663 |
| 200 | 2,457 ± 216 | 146 ± 10 | +6.20 ± 0.20 | -26,213 ± 566 | -1.27 ± 0.06 | -27,440 ± 625 |
| 400 | 358 ± 27 | 24 ± 2 | +6.30 ± 0.86 | -23,121 ± 547 | -1.47 ± 0.10 | -24,347 ± 517 |

**The market maker is the most latency-sensitive participant, by far.** Already at 1 ms it earns
about $580 less per 5 minutes than at 0.1 ms (paired, ~5 standard errors), and it turns into a loser
somewhere between 5 and 20 ms. The mechanism shows up in its markout: at 0.1 ms the price moves *in
its favour* after it trades (+0.17 bps at 1 s); by 50 ms it moves against it (−0.82 bps). A maker
has resting quotes; when the fair price moves it sends a cancel/replace, and until that lands the old
quote is still live. The longer that takes, the more often the outside market trades through the
stale quote first (adverse selection). Losses level off past ~200 ms: by then most quotes are stale
anyway.

**The latency arb barely cares, until it suddenly does.** Its P&L is flat (within noise) from 0.1 to
20 ms, −9 % at 50 ms, roughly half at 200 ms, and nearly zero at 400 ms. That shape is set by the
market: in this data the alts follow BTC with a lag of 150 ms (BNB), 250 ms (ETH) and 400 ms (SOL).
The arb's edge is that window. While its own latency is small next to the window, being faster buys
almost nothing; as latency approaches the window, it can only still catch the alts with the longest
lag, so it trades much less (24 fills instead of 371), and what it still catches is the biggest
moves (markout per fill goes *up*, +5.0 → +6.3 bps). So "how much is 1 ms worth" depends entirely on
how fast the signal decays, which is the real reason HFT firms measure their signal's half-life
before paying for speed.

## A. Retail market-data delay (the relay hop)

| relay delay (ms) | retail markout 1 s (bps) | retail markout 5 s (bps) | retail P&L ($) | latency arb P&L ($) | market maker P&L ($) | retail 1 s markout vs 0 ms, paired (bps) |
|---:|---:|---:|---:|---:|---:|---:|
| 0 | -0.18 ± 0.23 | -0.21 ± 0.32 | 1,565 ± 826 | 4,612 ± 351 | 1,334 ± 291 | 0 |
| 10 | -0.25 ± 0.21 | -0.49 ± 0.30 | 1,541 ± 892 | 4,638 ± 360 | 1,274 ± 292 | -0.07 ± 0.11 |
| 40 | -0.24 ± 0.24 | -0.23 ± 0.20 | 1,376 ± 904 | 4,653 ± 370 | 1,226 ± 327 | -0.06 ± 0.15 |
| 100 | -0.19 ± 0.21 | -0.39 ± 0.27 | 1,499 ± 924 | 4,642 ± 361 | 1,351 ± 309 | -0.01 ± 0.17 |
| 250 | -0.03 ± 0.21 | -0.26 ± 0.25 | 1,657 ± 857 | 4,662 ± 359 | 1,345 ± 290 | +0.16 ± 0.09 |

**A null result, and why.** Up to 250 ms of delay, the retail clients' fills are no worse (the paired
differences are all within two standard errors, and the largest, +0.16 ± 0.09 bps at 250 ms,
points the wrong way: slightly *better* fills). I
expected them to get worse, so it is worth saying why they don't in this model:

* Retail orders are mostly marketable and execute at the exchange's *current* price; only the
  decision is made on old data, not the price.
* Their signals are slow next to the delay: the momentum client looks at 2 s moves and holds for
  5-30 s, the dip buyer re-prices every 8 s, the TWAP slices every few seconds. 250 ms of staleness is
  small against those horizons.
* Nobody here targets retail. The latency arb makes its money against the *outside* quote (the
  replayed market's own lagging alts), not against the retail clients, which is why its P&L doesn't
  move with the retail delay at all.

To see retail get picked off, the model would need retail orders resting near the touch while faster
participants trade against them (for example a retail market maker). That is a good next experiment.

## What these numbers are and aren't

* The market is synthetic (`hftsim/datagen.py`) with a lead-lag *planted* in it, so the latency arb's
  absolute P&L says more about the generator than about real markets. The shapes (flat-then-cliff
  around the signal's lag, makers hurt first) are the interesting part, not the dollar amounts.
* The outside liquidity (the replayed quotes) never reacts or adapts; it is the counterparty the
  model doesn't account for.
* Strategy compute time is zero in the backtest; only network and gateway delays are modelled. The
  live system does measure compute time (the agents' decide-µs on the HFT consoles).
