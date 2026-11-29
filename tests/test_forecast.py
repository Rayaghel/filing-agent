"""Forecast model sanity checks on synthetic price series (no network)."""
import math

import numpy as np

from src.forecast import _ar1_params, _mean_reversion_forecast, backtest
from src.fundamentals import legacy_score_universe, score_universe


def test_mean_reversion_moves_toward_anchor():
    rng = np.random.default_rng(0)
    logp = np.log(5.0) + np.cumsum(rng.normal(0, 0.01, 200)) * 0.1
    logp[-1] = math.log(8.0)  # far above anchor
    mean, lo, hi, half_life = _mean_reversion_forecast(logp, 12, math.log(5.0))
    assert mean[-1] < 8.0
    assert all(lo < mean) and all(mean < hi)


def test_ar1_phi_bounded():
    x = np.log(np.linspace(3, 6, 300))
    mu, phi, sigma = _ar1_params(x, None)
    assert 0 <= phi <= 0.995


def test_backtest_reports_all_models():
    rng = np.random.default_rng(1)
    logp = np.log(4) + np.cumsum(rng.normal(0, 0.05, 240))
    bt = backtest(logp, None, horizons=(3, 12), n_origins=20)
    for m in ("random_walk", "arima", "mean_reversion"):
        assert bt[m]["3"]["mape"] is not None and bt[m]["3"]["n"] > 0


def _a(t, nde, margin, dd):
    return {"ticker": t, "growth": {"revenue_cagr_3y": 0.1},
            "ratios": {"net_debt_to_ebitda": nde, "ebitda_margin": margin, "fcf_margin": margin / 2,
                       "roe": 0.1, "ev_to_ebitda": 6, "fcf_yield": 0.05},
            "market": {"drawdown_52w": dd}}


def test_score_prefers_low_leverage_high_margin_and_flags_opportunity():
    rows = {r["ticker"]: r for r in legacy_score_universe([
        _a("GOOD", -0.5, 0.6, -0.4), _a("MID", 1.0, 0.4, -0.1), _a("BAD", 4.0, 0.1, -0.5)])}
    assert rows["GOOD"]["score"] > rows["MID"]["score"] > rows["BAD"]["score"]
    assert rows["GOOD"]["opportunity"] is True
    assert rows["BAD"]["opportunity"] is False


def test_time_travel_uses_no_future_data(monkeypatch):
    """Changing prices after the as-of date must not change the forecasts."""
    import src.forecast as fc
    rng = np.random.default_rng(2)
    base = list(np.exp(np.log(4) + np.cumsum(rng.normal(0, 0.04, 300))))
    dates = [f"{2000 + i // 12}-{i % 12 + 1:02d}-01" for i in range(300)]

    def fake_history(close):
        return lambda key: {"dates": dates, "close": close, "label": "X", "unit": "u", "source": "s",
                            "price": close[-1]}

    monkeypatch.setattr(fc, "commodity_history", fake_history(base))
    a = fc.time_travel("copper", 12)
    shocked = base[:-12] + [v * 3 for v in base[-12:]]
    monkeypatch.setattr(fc, "commodity_history", fake_history(shocked))
    b = fc.time_travel("copper", 12)
    assert a["as_of"] == b["as_of"]
    for m in ("arima", "mean_reversion", "random_walk"):
        assert a["models"][m]["mean"] == b["models"][m]["mean"]
    assert a["actual"] != b["actual"]


def test_new_rule_needs_quality_and_value():
    def a(t, nde, margin, value):
        x = _a(t, nde, margin, -0.1)
        x["valuation"] = {"value_score": value, "value_components": {},
                          "normalised_net_debt_to_ebitda": nde}
        return x
    rows = {r["ticker"]: r for r in score_universe([
        a("STRONG_CHEAP", -0.5, 0.6, 80), a("STRONG_DEAR", -0.4, 0.55, 30), a("WEAK_CHEAP", 4.0, 0.1, 90)])}
    assert rows["STRONG_CHEAP"]["opportunity"] is True
    assert rows["STRONG_DEAR"]["opportunity"] is False      # quality alone isn't enough
    assert rows["WEAK_CHEAP"]["opportunity"] is False       # cheap junk isn't enough
