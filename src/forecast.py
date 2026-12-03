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

12-month base case = average of "no change", the futures curve, and only those
models whose own rolling backtest beat "no change" (see model_gate). Models that
fail stay visible on the chart but don't move the base case.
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

# A model joins the 12-month base case only if its own rolling backtest beats
# "no change" by at least this much (relative MAPE), over at least GATE_MIN_N test
# dates. Smaller edges on ~30 overlapping 12-month windows are indistinguishable
# from noise, so they don't count.
GATE_MIN_IMPROVEMENT = 0.05
GATE_MIN_N = 20
MODEL_LABELS = {"random_walk": "No change", "futures": "Futures curve", "arima": "ARIMA",
                "mean_reversion": "Mean reversion", "drivers": "Driver model"}


def model_gate(model_bt: dict | None, rw_bt: dict | None) -> tuple[bool, str]:
    """(included?, reason) for one model's 12-month backtest vs 'no change'."""
    m = (model_bt or {}).get("mape")
    rw = (rw_bt or {}).get("mape")
    n = (model_bt or {}).get("n") or 0
    if m is None or rw is None or not rw:
        return False, "no backtest available"
    if n < GATE_MIN_N:
        return False, f"too few backtest dates ({n} < {GATE_MIN_N})"
    hit = (model_bt or {}).get("direction_hit_rate")
    hit_txt = f", direction right {hit:.0%}" if hit is not None else ""
    if m <= rw * (1 - GATE_MIN_IMPROVEMENT):
        return True, f"12-month error {m:.1%} vs {rw:.1%} for 'no change'{hit_txt}"
    verdict = "worse than" if m > rw else "not clearly better than"
    return False, f"12-month error {m:.1%}, {verdict} 'no change' ({rw:.1%}){hit_txt}"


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

    # Base case: "no change" and the futures curve always count; a statistical model
    # only joins if its OWN rolling backtest beats "no change" at 12 months.
    model_points = {"arima": float(ar_mean[-1]), "mean_reversion": float(mr_mean[-1])}
    model_bt = {"arima": bt["arima"]["12"], "mean_reversion": bt["mean_reversion"]["12"]}
    rw_bt = bt["random_walk"]["12"]
    if driver_model:
        model_points["drivers"] = float(driver_model["mean"][-1])
        model_bt["drivers"] = driver_info["backtest"]["drivers"]["12"]
        rw_bt_drivers = driver_info["backtest"]["random_walk"]["12"]
    base_points = {"random_walk": float(spot)}
    if curve_12:
        base_points["futures"] = float(curve_12)
    excluded = []
    for m, point in model_points.items():
        rw = rw_bt_drivers if m == "drivers" else rw_bt
        ok, reason = model_gate(model_bt[m], rw)
        if ok:
            base_points[m] = point
        else:
            excluded.append({"model": m, "reason": reason,
                             "mape_12m": model_bt[m].get("mape"), "random_walk_mape_12m": rw.get("mape")})
    if driver_model:
        driver_model["use_in_forward"] = "drivers" in base_points
    always = {"random_walk": "Benchmark: today's price (always included).",
              "futures": "The market's price for delivery in 12 months (always included; "
                         "not a model, and not backtested — no free history of curves)."}
    included = [{"model": m, "point_12m": p,
                 "mape_12m": (model_bt.get(m) or {}).get("mape"),
                 "why": always[m] if m in always else
                 model_gate(model_bt[m], rw_bt_drivers if m == "drivers" else rw_bt)[1]}
                for m, p in base_points.items()]
    anchor_note = (" Copper's mean-reversion backtest uses today's incentive-price anchor, which wasn't "
                   "known in the past (some look-ahead flatters it)." if anchors and "mean_reversion" in base_points
                   else "")
    scenarios = {
        "bear": float(ar_lo[-1]),
        "base": float(np.mean(list(base_points.values()))),
        "bull": float(ar_hi[-1]),
        "horizon_months": HORIZON,
        "base_models": list(base_points),
        "base_detail": included,
        "excluded": excluded,
        "gate": {"min_improvement": GATE_MIN_IMPROVEMENT, "min_n": GATE_MIN_N},
        "method": "Bear/bull = lower/upper edge of the ARIMA 80% band at 12 months "
                  "(roughly a 1-in-10 outcome each side). Base = simple average of today's price "
                  "('no change')" + (", the futures curve's 12-month price" if curve_12 else "")
                  + " and any model whose own rolling backtest beat 'no change' at 12 months by at least "
                  f"{GATE_MIN_IMPROVEMENT:.0%} (lower average error, ≥{GATE_MIN_N} test dates). "
                  + ("Included models: " + ", ".join(MODEL_LABELS[m] for m in base_points if m in model_points) + ". "
                     if any(m in model_points for m in base_points) else
                     "No model beat 'no change', so none is used. ")
                  + ("Excluded: " + "; ".join(f"{MODEL_LABELS[e['model']]} ({e['reason']})" for e in excluded) + "."
                     if excluded else "")
                  + anchor_note,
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
