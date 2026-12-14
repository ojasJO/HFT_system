"""Pure analytics used by the terminal (no Streamlit here, so every number is easy to test/explain)."""
import numpy as np
import pandas as pd

from hftsim import config


def mid_grid(q, start, end, step_ms):
    """Mid price sampled on a regular time grid (last value carried forward)."""
    s = q.set_index("t").mid
    s = s[~s.index.duplicated(keep="last")]
    return s.reindex(pd.date_range(start, end, freq=f"{step_ms}ms"), method="ffill").to_numpy()


def lead_lag(q_lead, q_lag, step_ms=25, max_lag_ms=1000, window_s=120):
    """Cross-correlate leader returns at t with follower returns at t+lag.
    Returns (lag_ms, rho, beta, lags, corrs). beta = regression slope of follower on lagged leader,
    i.e. 'a 1 bp BTC move becomes beta bp in the alt, lag_ms later'."""
    if len(q_lead) < 50 or len(q_lag) < 50:
        return None
    end = min(q_lead.t.iloc[-1], q_lag.t.iloc[-1])
    start = max(q_lead.t.iloc[0], q_lag.t.iloc[0], end - pd.Timedelta(seconds=window_s))
    if (end - start).total_seconds() < 10:
        return None
    rl = np.diff(np.log(mid_grid(q_lead, start, end, step_ms)))
    ra = np.diff(np.log(mid_grid(q_lag, start, end, step_ms)))
    ok = ~(np.isnan(rl) | np.isnan(ra))
    rl, ra = np.where(ok, rl, 0), np.where(ok, ra, 0)
    lags, corrs = [], []
    for k in range(0, max_lag_ms // step_ms + 1):
        x, y = (rl[:-k], ra[k:]) if k else (rl, ra)
        if x.std() == 0 or y.std() == 0:
            continue
        lags.append(k * step_ms)
        corrs.append(float(np.corrcoef(x, y)[0, 1]))
    if not corrs:
        return None
    i = int(np.argmax(corrs))
    k = lags[i] // step_ms
    x, y = (rl[:-k], ra[k:]) if k else (rl, ra)
    beta = float(np.cov(x, y)[0, 1] / x.var()) if x.var() else float("nan")
    return lags[i], corrs[i], beta, lags, corrs


def move_bps(q, horizon_ms):
    """Mid change over the last horizon_ms, in bps."""
    if len(q) < 2:
        return 0.0
    t_now = q.t.iloc[-1]
    past = q[q.t <= t_now - pd.Timedelta(milliseconds=horizon_ms)]
    ref = past.mid.iloc[-1] if len(past) else q.mid.iloc[0]
    return (q.mid.iloc[-1] / ref - 1) * 1e4


def avg_abs_move_bps(q, horizon_ms, step_ms=10):
    """Average |price change| over any horizon_ms window: how stale a quote gets in that time."""
    if len(q) < 50:
        return None
    g = mid_grid(q, q.t.iloc[0], q.t.iloc[-1], step_ms)
    k = max(1, horizon_ms // step_ms)
    g = g[~np.isnan(g)]
    if len(g) <= k:
        return None
    return float(np.mean(np.abs(np.log(g[k:] / g[:-k]))) * 1e4)


def microprice(s):
    """Size-weighted mid: leans toward the side with LESS size (that side is about to be taken out).
    Returns (microprice, deviation from mid in bps, imbalance in [-1, 1])."""
    bsz, asz = s.get("bsz") or 0, s.get("asz") or 0
    if bsz + asz <= 0 or not s.get("mid"):
        return None, 0.0, 0.0
    micro = (s["bid"] * asz + s["ask"] * bsz) / (bsz + asz)
    return micro, (micro / s["mid"] - 1) * 1e4, (bsz - asz) / (bsz + asz)


def candles(q, seconds=180, bar="2s"):
    if q.empty:
        return q
    q = q[q.t >= q.t.iloc[-1] - pd.Timedelta(seconds=seconds)]
    return q.set_index("t").mid.resample(bar).ohlc().dropna()


def attribution(a):
    """Split an agent's PnL into: edge (5 s markout x volume: did the price move its way after it
    traded?), fees (taker fees minus maker rebates) and market (everything else: holding inventory
    while the market moved, i.e. luck/beta)."""
    mo5 = (a.get("markout_bps") or {}).get("5s") or 0.0
    edge = mo5 * 1e-4 * (a.get("volume") or 0)
    fees = -(a.get("fees") or 0)
    return dict(edge=edge, fees=fees, market=(a.get("pnl") or 0) - edge - fees)


def pctl(v, q):
    return float(np.percentile(v, q)) if len(v) else None


ALTS = [s for s in config.SYMBOLS if s != config.LEADER]
