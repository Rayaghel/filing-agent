"""Commodity price forecasting with established statistical methods.

No LLM is involved here. Every model is a standard, documented technique and
is backtested so you can see how much (or little) to trust it:

1. Random walk ("no change")   - the benchmark every forecaster must beat.
2. ARIMA(1,1,1) on log prices  - classic Box-Jenkins time-series model.
3. Mean reversion to an anchor - AR(1) on log price pulled toward a long-run
   level set by the industry cost curve / incentive price (fundamental view).
4. Futures curve               - the price the market is paying today for
   delivery in future months (market-implied expectation, not backtested
   here because historical curves are not freely available).
"""
import math
import warnings

import numpy as np

from src.market import commodity_history, futures_curve
from src.universe import COMMODITIES

LB_PER_TONNE = 2204.62

# Long-run fundamental anchors, in each commodity's native unit, with sources.
# These are published third-party estimates, not model outputs.
ANCHORS = {
    "copper": {
        "floor": 3.75, "floor_label": "90th–95th pct cost curve (~3.5–4.0 $/lb, Wood Mackenzie)",
        "incentive": 5.00, "incentive_label": "Incentive price for new mines (Macquarie ~$10.2k/t ≈ 4.6 $/lb; UBS 5.5 $/lb)",
    },
}

HORIZON = 12


def _monthly_log(key: str, years: int = 25):
    h = commodity_history(key)
    dates, close = h["dates"], np.array(h["close"], dtype=float)
    n = years * 12
    return h, dates[-n:], np.log(close[-n:])


def _arima_forecast(logp: np.ndarray, steps: int):
    from statsmodels.tsa.arima.model import ARIMA
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        res = ARIMA(logp, order=(1, 1, 1)).fit()
        fc = res.get_forecast(steps)
        mean = fc.predicted_mean
        ci80 = fc.conf_int(alpha=0.2)
    return np.exp(mean), np.exp(ci80[:, 0]), np.exp(ci80[:, 1])


def _ar1_params(logp: np.ndarray, anchor_log: float | None):
    """Estimate phi in (x_t - mu) = phi (x_{t-1} - mu) + e. mu fixed to anchor if given."""
    mu = anchor_log if anchor_log is not None else logp.mean()
    x = logp - mu
    phi = float(np.dot(x[1:], x[:-1]) / np.dot(x[:-1], x[:-1]))
    phi = min(max(phi, 0.0), 0.995)
    sigma = float(np.std(x[1:] - phi * x[:-1]))
    return mu, phi, sigma


def _mean_reversion_forecast(logp: np.ndarray, steps: int, anchor_log: float | None):
    mu, phi, sigma = _ar1_params(logp, anchor_log)
    x0 = logp[-1] - mu
    mean, lo, hi = [], [], []
    var = 0.0
    for h in range(1, steps + 1):
        m = mu + (phi ** h) * x0
        var = var * phi ** 2 + sigma ** 2
        sd = math.sqrt(var)
        mean.append(math.exp(m))
        lo.append(math.exp(m - 1.2816 * sd))
        hi.append(math.exp(m + 1.2816 * sd))
    half_life = math.log(0.5) / math.log(phi) if 0 < phi < 1 else None
    return np.array(mean), np.array(lo), np.array(hi), half_life


def backtest(logp: np.ndarray, anchor_log: float | None, horizons=(3, 6, 12), n_origins: int = 60,
             min_train: int = 120) -> dict:
    """Rolling-origin backtest. Returns mean absolute % error per model and horizon."""
    errors = {m: {h: [] for h in horizons} for m in ("random_walk", "arima", "mean_reversion")}
    hits = {m: {h: [] for h in horizons} for m in ("arima", "mean_reversion")}
    T = len(logp)
    maxh = max(horizons)
    start = max(min_train, T - n_origins - maxh)
    for origin in range(start, T - maxh, 2):  # every 2nd month keeps it fast
        train = logp[:origin]
        last = math.exp(train[-1])
        try:
            ar, _, _ = _arima_forecast(train, maxh)
        except Exception:
            continue
        mr, _, _, _ = _mean_reversion_forecast(train, maxh, anchor_log)
        for h in horizons:
            actual = math.exp(logp[origin + h - 1])
            errors["random_walk"][h].append(abs(last / actual - 1))
            errors["arima"][h].append(abs(ar[h - 1] / actual - 1))
            errors["mean_reversion"][h].append(abs(mr[h - 1] / actual - 1))
            up = actual > last
            hits["arima"][h].append((ar[h - 1] > last) == up)
            hits["mean_reversion"][h].append((mr[h - 1] > last) == up)
    out = {}
    for m, by_h in errors.items():
        out[m] = {}
        for h, e in by_h.items():
            out[m][str(h)] = {
                "mape": float(np.mean(e)) if e else None,
                "direction_hit_rate": float(np.mean(hits[m][h])) if m in hits and hits[m][h] else None,
                "n": len(e),
            }
    return out


def _add_months(iso: str, k: int) -> str:
    y, m = int(iso[:4]), int(iso[5:7])
    m0 = m - 1 + k
    return f"{y + m0 // 12}-{m0 % 12 + 1:02d}"


def _clean_curve(curve: list[dict]) -> list[dict]:
    """Drop illiquid contracts whose last trade is far off its neighbours."""
    if len(curve) < 3:
        return curve
    prices = [c["price"] for c in curve]
    med = float(np.median(prices))
    return [c for c in curve if abs(c["price"] / med - 1) < 0.15]


def forecast_commodity(key: str) -> dict:
    hist, dates, logp = _monthly_log(key)
    spot = hist["price"] or float(math.exp(logp[-1]))
    anchors = ANCHORS.get(key)
    anchor_log = math.log(anchors["incentive"]) if anchors else None

    last_month = dates[-1][:7]
    months = [_add_months(last_month, k) for k in range(1, HORIZON + 1)]

    ar_mean, ar_lo, ar_hi = _arima_forecast(logp, HORIZON)
    mr_mean, mr_lo, mr_hi, half_life = _mean_reversion_forecast(logp, HORIZON, anchor_log)
    curve = _clean_curve(futures_curve(key)) if "curve_root" in COMMODITIES[key] else []
    curve_12 = next((c["price"] for c in curve if c["month"] == months[-1]), None)
    if curve_12 is None and curve:
        curve_12 = curve[min(len(curve), HORIZON) - 1]["price"]

    bt = backtest(logp, anchor_log)

    # Macro-driver model (copper, gold): explains moves; joins the forecast only if
    # its own backtest beats "no change" at 12 months.
    driver_info, driver_model = None, None
    from src import drivers
    if key in drivers.COMMODITY_DRIVERS:
        try:
            driver_info = drivers.analyse(key)
            hz = {int(h): v for h, v in driver_info["forecast"]["horizons"].items()}
            if hz:
                driver_model = {"label": "Driver model (macro leading indicators)", "months": months,
                                "mean": [round(x, 4) for x in drivers.path_from_horizons(spot, hz)],
                                "use_in_forward": driver_info["use_in_forward"],
                                "backtest": driver_info["backtest"]}
        except Exception as e:  # data source hiccup: keep the other models
            driver_info = {"error": str(e)}

    base_candidates = [float(ar_mean[-1]), float(mr_mean[-1])] + ([curve_12] if curve_12 else [])
    if driver_model and driver_model["use_in_forward"]:
        base_candidates.append(driver_model["mean"][-1])
    scenarios = {
        "bear": float(ar_lo[-1]),
        "base": float(np.mean(base_candidates)),
        "bull": float(ar_hi[-1]),
        "horizon_months": HORIZON,
        "method": "Bear/bull = lower/upper edge of the ARIMA 80% band at 12 months "
                  "(roughly a 1-in-10 outcome each side); base = average of the ARIMA, "
                  "mean-reversion and futures-curve 12-month points"
                  + (", plus the driver model (it beat 'no change' in its backtest)."
                     if driver_model and driver_model["use_in_forward"] else "."),
    }

    return {
        "key": key,
        "label": hist["label"],
        "unit": hist["unit"],
        "source": hist["source"],
        "spot": spot,
        "history": {"dates": dates[-120:], "close": [round(math.exp(v), 4) for v in logp[-120:]]},
        "models": {
            "random_walk": {"label": "Random walk (no change)", "months": months, "mean": [spot] * HORIZON},
            "arima": {"label": "ARIMA(1,1,1)", "months": months, "mean": ar_mean.round(4).tolist(),
                      "lo80": ar_lo.round(4).tolist(), "hi80": ar_hi.round(4).tolist()},
            "mean_reversion": {
                "label": "Mean reversion to " + ("incentive price" if anchors else "25y average"),
                "months": months, "mean": mr_mean.round(4).tolist(),
                "lo80": mr_lo.round(4).tolist(), "hi80": mr_hi.round(4).tolist(),
                "half_life_months": round(half_life, 1) if half_life else None,
            },
            "futures": {"label": "Futures curve (market-implied)", "points": curve},
            **({"drivers": driver_model} if driver_model else {}),
        },
        "drivers": driver_info,
        "anchors": anchors,
        "backtest": bt,
        "scenarios": scenarios,
    }


def month_end(month: str):
    import calendar
    from datetime import date
    y, m = int(month[:4]), int(month[5:7])
    return date(y, m, calendar.monthrange(y, m)[1])


def _cached_ai_pick(key: str, as_of_month: str) -> dict | None:
    """An AI-pick replay for this month-end, if one was already made (never calls the LLM)."""
    from src.config import PROCESSED_DIR
    path = PROCESSED_DIR / "ai_backtest_cache" / f"{key}_{month_end(as_of_month).isoformat()}.json"
    if path.exists():
        import json
        return json.loads(path.read_text())
    return None


def time_travel(key: str, months_back: int, horizon: int = HORIZON) -> dict:
    """Re-run the models as if today were `months_back` months ago.

    Only data available at that date is used to fit the models (no peeking),
    then the forecasts are compared with what actually happened afterwards.
    Caveats: the mean-reversion anchor is today's estimate, and historical
    futures curves are not freely available, so the futures model is omitted.
    """
    hist, dates, logp = _monthly_log(key)
    months_back = int(max(1, min(months_back, len(logp) - 121)))
    cut = len(logp) - months_back           # index of the first "future" month
    train = logp[:cut]
    as_of = dates[cut - 1][:7]
    anchors = ANCHORS.get(key)
    anchor_log = math.log(anchors["incentive"]) if anchors else None

    ar_mean, ar_lo, ar_hi = _arima_forecast(train, horizon)
    mr_mean, _, _, _ = _mean_reversion_forecast(train, horizon, anchor_log)
    start_price = float(math.exp(train[-1]))
    months = [_add_months(as_of, k) for k in range(1, horizon + 1)]
    actual = [round(float(math.exp(v)), 4) for v in logp[cut:cut + horizon]]

    def score(pred):
        n = len(actual)
        if n == 0:
            return None
        errs = [abs(p / a - 1) for p, a in zip(pred[:n], actual)]
        flat = abs(pred[n - 1] / start_price - 1) < 1e-9
        direction_ok = None if flat else (pred[n - 1] > start_price) == (actual[-1] > start_price)
        return {"mape": float(np.mean(errs)), "error_at_last": float(pred[n - 1] / actual[-1] - 1),
                "direction_correct": direction_ok, "months_realised": n}

    models = {
        "random_walk": {"label": "Random walk (no change)", "mean": [start_price] * horizon},
        "arima": {"label": "ARIMA(1,1,1)", "mean": ar_mean.round(4).tolist(),
                  "lo80": ar_lo.round(4).tolist(), "hi80": ar_hi.round(4).tolist()},
        "mean_reversion": {"label": "Mean reversion", "mean": mr_mean.round(4).tolist()},
    }
    from src import drivers
    if key in drivers.COMMODITY_DRIVERS:
        try:
            panel = drivers.load_panel(key)
            if as_of in panel["months"]:
                fc = drivers.forecast_as_of(panel, panel["months"].index(as_of))
                if fc:
                    models["drivers"] = {"label": "Driver model",
                                         "mean": [round(x, 4) for x in drivers.path_from_horizons(start_price, fc)][:horizon]}
        except Exception:
            pass
    ai = _cached_ai_pick(key, as_of)
    if ai:
        models["ai_pick"] = {"label": "AI pick (news then)",
                             "mean": [round(start_price * math.exp(math.log(ai["ai_price"] / start_price) * k / horizon), 4)
                                      for k in range(1, horizon + 1)],
                             "summary": ai.get("summary"), "confidence": ai.get("confidence"),
                             "headlines": ai.get("sample_headlines", []), "n_headlines": ai.get("n_headlines")}
    for m in models.values():
        m["score"] = score(m["mean"])
    inside = [lo <= a <= hi for a, lo, hi in zip(actual, ar_lo, ar_hi)]
    ranked = sorted((k for k in models if models[k]["score"]), key=lambda k: models[k]["score"]["mape"])

    return {
        "key": key, "label": hist["label"], "unit": hist["unit"],
        "as_of": as_of, "months_back": months_back, "start_price": start_price,
        "history": {"dates": [d[:7] for d in dates[max(0, cut - 36):cut]],
                    "close": [round(float(math.exp(v)), 4) for v in logp[max(0, cut - 36):cut]]},
        "months": months, "actual": actual, "models": models,
        "ai_available": key in ("copper", "gold"),
        "arima_band_hit_rate": float(np.mean(inside)) if inside else None,
        "best_model": ranked[0] if ranked else None,
        "caveats": [
            "Models were fitted only on prices available up to " + as_of + ".",
            "Futures-curve forecasts are omitted: historical curves aren't freely available.",
        ] + (["Mean reversion uses today's incentive-price estimate, which wasn't known then (slight look-ahead)."]
             if anchors else []),
    }
