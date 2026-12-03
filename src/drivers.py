"""What moves copper and gold: macro drivers, attribution, a leading-indicator
forecast and scenarios.

Three uses, kept separate on purpose:

1. Attribution (explains the past): monthly price changes regressed on same-month
   driver changes. "Copper fell 8% in 3 months: dollar -3%, China -2%, rest -3%."
2. Forecast (leading indicators): ridge regression of the NEXT 3/6/12-month price
   change on information known today (recent driver moves, levels, momentum,
   distance from the long-run price). Backtested with rolling origins exactly like
   the other models; it only feeds the forward valuation if it beats "no change".
3. Scenarios: "if the dollar rises 5% over a year…" -> price, via the attribution
   betas. Not a forecast — a what-if.

Data: FRED (free). China demand proxy = China's monthly imports (published with
a delay, so lagged 2 months).
"""
import math

import numpy as np

from src.market import commodity_history, fred_series

DRIVERS = {
    # key: (FRED id, label, transform, publication lag in months, unit)
    "dollar": ("DTWEXBGS", "US dollar (broad index)", "log", 0, "index"),
    "real_yield": ("DFII10", "US 10-year real yield", "level", 0, "%"),
    "inflation_exp": ("T10YIE", "US 10-year inflation expectations", "level", 0, "%"),
    "oil": ("DCOILWTICO", "Oil (WTI)", "log", 0, "$/bbl"),
    "vix": ("VIXCLS", "Market fear (VIX)", "level", 0, "index"),
    "china_imports": ("XTIMVA01CNM667S", "China imports (demand proxy)", "log", 2, "USD"),
    "us_industry": ("INDPRO", "US industrial production", "log", 1, "index"),
    # free supply-side data (src/supply.py)
    "lme_stocks": ("supply:lme", "LME copper warehouse stocks", "log", 0, "t"),
    "visible_stocks": ("supply:visible", "Exchange stocks (LME + Shanghai)", "log", 0, "t"),
}

COMMODITY_DRIVERS = {
    "copper": ["dollar", "china_imports", "us_industry", "oil", "vix", "real_yield", "lme_stocks"],
    "gold": ["real_yield", "dollar", "inflation_exp", "vix", "oil"],
}

WHY = {
    "copper": {
        "dollar": "Metals are priced in dollars; a stronger dollar makes copper dearer for everyone else.",
        "china_imports": "China buys about half the world's copper; its imports track industrial demand.",
        "us_industry": "Factory output drives demand for wire, motors and equipment.",
        "oil": "Energy is a big mining cost and a gauge of overall commodity demand.",
        "vix": "When markets are fearful, investors sell cyclical assets like copper.",
        "real_yield": "Higher real rates raise the cost of holding inventory and slow growth.",
        "lme_stocks": "Metal sitting in exchange warehouses: rising stocks signal a looser market, falling stocks a tighter one.",
    },
    "gold": {
        "real_yield": "Gold pays no interest; when inflation-adjusted bond yields rise, gold becomes less attractive.",
        "dollar": "Gold is priced in dollars; a stronger dollar usually weighs on it.",
        "inflation_exp": "Gold is bought as an inflation hedge.",
        "vix": "Fear in markets drives safe-haven buying.",
        "oil": "Oil feeds inflation expectations and mining costs.",
    },
}

START = "2006-03"   # broad dollar index starts 2006
RIDGE = 3.0
HORIZONS = (3, 6, 12)


# ------------------------------------------------------------------ data

def _monthly(series: dict) -> dict[str, float]:
    """Average of daily/monthly observations per calendar month."""
    acc: dict[str, list] = {}
    for d, v in zip(series["dates"], series["close"]):
        acc.setdefault(d[:7], []).append(v)
    return {m: sum(v) / len(v) for m, v in acc.items()}


def _add(month: str, k: int) -> str:
    y, m = int(month[:4]), int(month[5:7]) - 1 + k
    return f"{y + m // 12}-{m % 12 + 1:02d}"


def _supply_series(sid: str) -> dict[str, float]:
    """Monthly series from src.supply, e.g. 'supply:lme' or 'supply:visible'."""
    from src import supply
    field = sid.split(":", 1)[1]
    return {m: r[field] for m, r in supply.copper_monthly().items() if r.get(field) is not None}


def load_panel(key: str, extra_drivers: list[str] | None = None) -> dict:
    """Aligned monthly panel: price + drivers (lag-shifted so each month only uses
    figures that were published by then)."""
    h = commodity_history(key)
    price = {d[:7]: c for d, c in zip(h["dates"], h["close"])}
    raw = {}
    for name in (extra_drivers or COMMODITY_DRIVERS[key]):
        sid, _, _, lag, _ = DRIVERS[name]
        m = _supply_series(sid) if sid.startswith("supply:") else _monthly(fred_series(sid))
        raw[name] = {_add(k, lag): v for k, v in m.items()}   # value becomes known `lag` months later
    months = sorted(m for m in price if m >= START and all(m in raw[n] for n in raw))
    # the current month may be partial for prices but drivers may lag; keep months with full data
    return {"months": months, "price": [price[m] for m in months],
            "drivers": {n: [raw[n][m] for m in months] for n in raw}, "unit": h["unit"], "label": h["label"]}


def _x(name: str, vals: np.ndarray) -> np.ndarray:
    """Transform a driver series for differencing: log for prices/indices, raw for rates."""
    return np.log(vals) if DRIVERS[name][2] == "log" else vals


# ------------------------------------------------------------------ 1. attribution

def _betas(panel: dict, k: int, window_years: int = 10) -> tuple[dict, float, int]:
    """OLS of k-month price changes on k-month driver changes over the last N years.
    k=1 explains month-to-month moves; k=12 matches 12-month scenarios (overlapping
    windows, so its R² is flattered)."""
    names = list(panel["drivers"])
    p = np.log(np.array(panel["price"]))
    X = np.column_stack([(lambda x: x[k:] - x[:-k])(_x(n, np.array(panel["drivers"][n]))) for n in names])
    y = p[k:] - p[:-k]
    n = min(len(y), window_years * 12)
    A = np.column_stack([np.ones(n), X[-n:]])
    coef, *_ = np.linalg.lstsq(A, y[-n:], rcond=None)
    r2 = 1 - np.sum((y[-n:] - A @ coef) ** 2) / np.sum((y[-n:] - y[-n:].mean()) ** 2)
    return {nm: float(c) for nm, c in zip(names, coef[1:])}, float(r2), n


def attribution(panel: dict, window_years: int = 10) -> dict:
    """Split past moves into driver contributions. Monthly betas explain the last
    3 months; 12-month betas explain the last year and drive the scenarios."""
    names = list(panel["drivers"])
    p = np.log(np.array(panel["price"]))
    betas, r2, n = _betas(panel, 1, window_years)
    betas12, r2_12, _ = _betas(panel, 12, window_years)

    def explain(k: int, b: dict) -> dict:
        if len(p) <= k:
            return {}
        actual = float(p[-1] - p[-1 - k])
        contrib = {nm: b[nm] * float(_x(nm, np.array(panel["drivers"][nm]))[-1]
                                       - _x(nm, np.array(panel["drivers"][nm]))[-1 - k]) for nm in names}
        return {"months": k, "actual": math.exp(actual) - 1,
                "contributions": {nm: math.exp(v) - 1 for nm, v in contrib.items()},
                "unexplained": math.exp(actual - sum(contrib.values())) - 1,
                "from": panel["months"][-1 - k], "to": panel["months"][-1]}

    return {"betas": betas, "r2": r2, "betas_12m": betas12, "r2_12m": r2_12, "window_months": n,
            "explain_3m": explain(3, betas), "explain_12m": explain(12, betas12)}


# ------------------------------------------------------------------ 2. leading-indicator forecast

def _features(panel: dict) -> tuple[np.ndarray, list[str]]:
    """Information known at the end of each month t."""
    p = np.log(np.array(panel["price"]))
    cols, names = [], []
    for n, vals in panel["drivers"].items():
        x = _x(n, np.array(vals))
        for k in (3, 12):
            ch = np.full(len(x), np.nan)
            ch[k:] = x[k:] - x[:-k]
            cols.append(ch)
            names.append(f"{n}_chg{k}")
        if DRIVERS[n][2] == "level":
            cols.append(x.copy())
            names.append(f"{n}_level")
    mom = np.full(len(p), np.nan)
    mom[12:] = p[12:] - p[:-12]
    cols.append(mom)
    names.append("price_momentum_12m")
    gap = np.full(len(p), np.nan)
    for t in range(60, len(p)):
        gap[t] = p[t] - p[max(0, t - 120):t + 1].mean()   # distance from ~10y average
    cols.append(gap)
    names.append("gap_to_10y_avg")
    return np.column_stack(cols), names


def _ridge_fit(X, y, lam=RIDGE):
    mu, sd = X.mean(0), X.std(0)
    sd[sd == 0] = 1
    Z = (X - mu) / sd
    A = Z.T @ Z + lam * len(y) / 50 * np.eye(Z.shape[1])
    w = np.linalg.solve(A, Z.T @ (y - y.mean()))
    return {"w": w, "b": y.mean(), "mu": mu, "sd": sd}


def _ridge_predict(m, X):
    return ((X - m["mu"]) / m["sd"]) @ m["w"] + m["b"]


def _fit_at(F, p, t: int, h: int, min_train: int = 60):
    """Fit on samples whose h-month outcome was already known at month t (no peeking)."""
    idx = [s for s in range(t - h + 1) if not np.isnan(F[s]).any()]
    if len(idx) < min_train:
        return None
    y = np.array([p[s + h] - p[s] for s in idx])
    return _ridge_fit(F[idx], y)


def forecast_as_of(panel: dict, t: int) -> dict | None:
    """Driver-model forecast made at month index t: {h: expected log change}."""
    F, names = _features(panel)
    p = np.log(np.array(panel["price"]))
    if np.isnan(F[t]).any():
        return None
    out = {}
    for h in HORIZONS:
        m = _fit_at(F, p, t, h)
        if m is None:
            return None
        out[h] = float(_ridge_predict(m, F[t:t + 1])[0])
    return out


def path_from_horizons(spot: float, fc: dict) -> list[float]:
    """Monthly path 1..12 by interpolating the 3/6/12-month log-change forecasts."""
    pts = [(0, 0.0)] + sorted(fc.items())
    path = []
    for k in range(1, 13):
        for (a, va), (b, vb) in zip(pts, pts[1:]):
            if a <= k <= b:
                path.append(spot * math.exp(va + (vb - va) * (k - a) / (b - a)))
                break
    return path


def backtest(panel: dict, n_origins: int = 60) -> dict:
    p = np.log(np.array(panel["price"]))
    T = len(p)
    res = {"drivers": {str(h): [] for h in HORIZONS}, "random_walk": {str(h): [] for h in HORIZONS}}
    hits = {str(h): [] for h in HORIZONS}
    for t in range(max(80, T - n_origins - 12), T - 12, 2):
        fc = forecast_as_of(panel, t)
        if not fc:
            continue
        for h in HORIZONS:
            actual = math.exp(p[t + h] - p[t])
            pred = math.exp(fc[h])
            res["drivers"][str(h)].append(abs(pred / actual - 1))
            res["random_walk"][str(h)].append(abs(1 / actual - 1))
            hits[str(h)].append((fc[h] > 0) == (p[t + h] > p[t]))
    out = {}
    for m, by in res.items():
        out[m] = {h: {"mape": float(np.mean(v)) if v else None, "n": len(v),
                      "direction_hit_rate": float(np.mean(hits[h])) if m == "drivers" and hits[h] else None}
                  for h, v in by.items()}
    return out


def leading_contributions(panel: dict, h: int = 12) -> list[dict]:
    """Which features push today's 12-month forecast up or down (standardised coef × value)."""
    F, names = _features(panel)
    p = np.log(np.array(panel["price"]))
    t = len(p) - 1
    m = _fit_at(F, p, t, h)
    if m is None or np.isnan(F[t]).any():
        return []
    z = (F[t] - m["mu"]) / m["sd"]
    contrib = z * m["w"]
    order = np.argsort(-np.abs(contrib))
    return [{"feature": names[i], "contribution": float(contrib[i])} for i in order[:8]]


# ------------------------------------------------------------------ 3. scenarios

def scenario_price(spot: float, betas: dict, changes: dict) -> float:
    """Price after 12 months if drivers change by `changes`.
    For log drivers, a change is a fraction (0.05 = +5%); for level drivers, absolute points."""
    total = 0.0
    for n, ch in changes.items():
        if n not in betas or ch is None:
            continue
        dx = math.log(1 + ch) if DRIVERS[n][2] == "log" else ch
        total += betas[n] * dx
    return spot * math.exp(total)


PRESETS = {
    "copper": {
        "China slowdown": {"china_imports": -0.15, "us_industry": -0.03, "oil": -0.15, "vix": 8},
        "Strong dollar": {"dollar": 0.08},
        "Soft landing + weaker dollar": {"dollar": -0.06, "us_industry": 0.02, "china_imports": 0.05},
        "Risk-off crash": {"vix": 20, "oil": -0.30, "china_imports": -0.10, "dollar": 0.05},
    },
    "gold": {
        "Rate cuts": {"real_yield": -1.0, "dollar": -0.04},
        "Higher-for-longer rates": {"real_yield": 1.0, "dollar": 0.05},
        "Inflation scare": {"inflation_exp": 0.75, "oil": 0.25},
        "Risk-off crash": {"vix": 20, "dollar": 0.04, "real_yield": -0.5},
    },
}


# ------------------------------------------------------------------ public

def truncate(panel: dict, as_of: str) -> dict:
    """The panel as it looked at the end of month `as_of` (no later data)."""
    n = sum(1 for m in panel["months"] if m <= as_of)
    return {**panel, "months": panel["months"][:n], "price": panel["price"][:n],
            "drivers": {k: v[:n] for k, v in panel["drivers"].items()}}


def _gate(bt: dict) -> tuple[bool, str]:
    from src.forecast import model_gate
    return model_gate(bt["drivers"]["12"], bt["random_walk"]["12"])


def analyse(key: str, as_of: str | None = None) -> dict | None:
    """Driver analysis today, or as it would have looked at the end of month `as_of`."""
    if key not in COMMODITY_DRIVERS:
        return None
    panel = load_panel(key)
    if as_of:
        panel = truncate(panel, as_of)
    att = attribution(panel)
    t = len(panel["months"]) - 1
    fc = forecast_as_of(panel, t)
    spot = panel["price"][-1]
    bt = backtest(panel)
    current = []
    for n in COMMODITY_DRIVERS[key]:
        sid, label, tr, lag, unit = DRIVERS[n]
        vals = panel["drivers"][n]
        x = _x(n, np.array(vals))
        ch3 = float(x[-1] - x[-4]) if len(x) > 3 else None
        effect = att["betas"][n] * ch3 if ch3 is not None else None
        current.append({
            "driver": n, "label": label, "fred": sid, "unit": unit, "lag_months": lag,
            "value": vals[-1], "as_of": panel["months"][-1 - 0],
            "change_3m": (math.exp(ch3) - 1) if (ch3 is not None and tr == "log") else ch3,
            "change_kind": "pct" if tr == "log" else "points",
            "beta": att["betas"][n],
            "effect_3m": (math.exp(effect) - 1) if effect is not None else None,
            "why": WHY[key][n],
        })
    return {
        "key": key,
        "as_of": panel["months"][-1],
        "spot_month_avg": spot,
        "drivers": current,
        "attribution": att,
        "forecast": {"horizons": {str(h): v for h, v in (fc or {}).items()},
                     "path": path_from_horizons(spot, fc) if fc else None},
        "leading_contributions": leading_contributions(panel),
        "backtest": bt,
        # strict: same gate as every other model (must beat 'no change' by a clear margin)
        "use_in_forward": _gate(bt)[0],
        "use_in_forward_reason": _gate(bt)[1],
        "presets": PRESETS[key],
        "notes": "Attribution explains past moves; the forecast uses only information known at each date; "
                 "scenarios are what-ifs from the attribution betas, not predictions.",
    }
