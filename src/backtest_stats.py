"""Honest statistics for the strategy backtest (src/backtest.py).

A strategy's 12-month return starts every month, so consecutive months share 11 of
their 12 months: the ~110 monthly numbers are really only ~9 independent ones.
Plain averages and t-tests on them look far more certain than they are. This module
adds two estimates that respect the overlap:

  - non-overlapping t-test: keep only months spaced `horizon` months apart (so the
    return windows don't overlap), t-test the average excess return against 0. Done for
    every possible starting month; the median p-value is reported.
  - moving-block bootstrap: resample the monthly excess series in blocks of
    `horizon` consecutive months (keeps the overlap structure), 90% range of the average.

Both assume the past distribution of excess returns is representative of the future,
and neither fixes survivorship bias or data-mining across many rules.
"""
import math
import statistics

import numpy as np

try:
    from scipy import stats as _sps
except Exception:   # scipy missing: fall back to the normal approximation
    _sps = None


def _mi(month: str) -> int:
    return int(month[:4]) * 12 + int(month[5:7]) - 1


def _t_p(xs: list[float]) -> tuple[float | None, float | None]:
    """Two-sided one-sample t-test of mean(xs) == 0."""
    n = len(xs)
    if n < 3:
        return None, None
    sd = statistics.stdev(xs)
    if sd == 0:
        return None, None
    t = statistics.mean(xs) / (sd / math.sqrt(n))
    if _sps is not None:
        p = float(2 * _sps.t.sf(abs(t), n - 1))
    else:
        p = math.erfc(abs(t) / math.sqrt(2))
    return t, p


def non_overlapping_test(series: list[dict], horizon: int) -> dict:
    """t-test using only months `horizon` apart, repeated for each start offset."""
    if not series:
        return {"n": 0, "p": None, "t": None}
    base = _mi(series[0]["month"])
    runs = []
    for off in range(horizon):
        xs = [s["excess"] for s in series if (_mi(s["month"]) - base) % horizon == off]
        t, p = _t_p(xs)
        if p is not None:
            runs.append((t, p, len(xs)))
    if not runs:
        return {"n": 0, "p": None, "t": None}
    return {"n": round(statistics.median(r[2] for r in runs)),
            "t": round(statistics.median(r[0] for r in runs), 2),
            "p": round(statistics.median(r[1] for r in runs), 3),
            "p_range": [round(min(r[1] for r in runs), 3), round(max(r[1] for r in runs), 3)]}


def block_bootstrap(series: list[dict], horizon: int, n_boot: int = 2000, seed: int = 7) -> dict:
    """Moving-block bootstrap (block = horizon months) of the average monthly excess return."""
    x = np.array([s["excess"] for s in series], dtype=float)
    n = len(x)
    if n < 2 * horizon:
        return {"lo90": None, "hi90": None, "p_boot": None}
    rng = np.random.default_rng(seed)
    b = horizon
    n_blocks = math.ceil(n / b)
    starts = rng.integers(0, n - b + 1, size=(n_boot, n_blocks))
    idx = (starts[:, :, None] + np.arange(b)[None, None, :]).reshape(n_boot, -1)[:, :n]
    means = x[idx].mean(axis=1)
    lo, hi = np.percentile(means, [5, 95])
    # two-sided bootstrap p: how often the resampled mean lands on the other side of 0,
    # after centring the bootstrap distribution on 0 (null of no edge)
    centred = means - means.mean()
    p = float(np.mean(np.abs(centred) >= abs(x.mean())))
    return {"lo90": round(float(lo), 4), "hi90": round(float(hi), 4), "p_boot": round(p, 3)}


def strategy_stats(series: list[dict], horizon: int) -> dict:
    """All significance numbers for one strategy at one horizon (series: [{month, excess}])."""
    series = sorted((s for s in series if s.get("excess") is not None), key=lambda s: s["month"])
    if not series:
        return {}
    nov = non_overlapping_test(series, horizon)
    boot = block_bootstrap(series, horizon)
    span = _mi(series[-1]["month"]) - _mi(series[0]["month"]) + 1
    return {"independent_periods": round(span / horizon, 1),
            "nonoverlap_n": nov["n"], "nonoverlap_t": nov["t"], "p": nov["p"],
            "p_range": nov.get("p_range"), **boot}


NOTE = ("90% range: block bootstrap of the average excess return (blocks of h months keep the "
        "overlap between months). p: t-test on months h apart only (non-overlapping windows), median "
        "over the h possible start months; p < 0.05 means the average would rarely be this far from 0 "
        "by luck alone. With 8 rules x 2 horizons tested, about one p < 0.05 is expected by chance.")


def add_stats(summary: dict) -> dict:
    """Add 'stats' to each strategy/horizon of a backtest summary in place."""
    for g in summary.values():
        for h, x in g["horizons"].items():
            if g is summary.get("universe"):
                continue
            x["stats"] = strategy_stats(x.get("series") or [], int(h))
    return summary
