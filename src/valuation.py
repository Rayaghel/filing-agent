"""Through-the-cycle valuation and the Quality / Value / Opportunity scores.

Why this exists: mining earnings swing with commodity prices. At a price peak,
trailing EBITDA is inflated, so EV/EBITDA looks cheap exactly when the stock is
expensive. This module values each company three ways:

  current     - trailing figures at the prices actually realised (as filed)
  normalised  - the same business at LONG-RUN commodity prices
                (10-year average, inflation-adjusted to today's dollars)
  forward     - next 12 months at the forecast models' expected prices,
                adjusted for production guidance extracted from filings

Simplifications (stated in the UI): costs are held constant when prices
change; when volumes change, EBITDA moves proportionally; a 30% tax rate
converts EBITDA changes into free-cash-flow changes.

Pure functions only — the backtest reuses them with point-in-time inputs.
"""
import math

TAX_RATE = 0.30
LONG_RUN_YEARS = 10
CYCLE_WARNING = 0.40          # commodity >40% above long-run -> peak-cycle warning
OPPORTUNITY_QUALITY = 60
OPPORTUNITY_VALUE = 60


# ---------------------------------------------------------------- price deck

def _month_index(dates: list[str], month: str) -> int | None:
    """Index of the last date whose month <= month."""
    idx = None
    for i, d in enumerate(dates):
        if d[:7] <= month:
            idx = i
        else:
            break
    return idx


def long_run_price(hist: dict, cpi: dict, as_of: str, years: int = LONG_RUN_YEARS) -> float | None:
    """Average monthly price over `years`, each month inflated to `as_of` dollars."""
    end = _month_index(hist["dates"], as_of)
    if end is None or end < 12:
        return None
    cpi_by_month = {d[:7]: v for d, v in zip(cpi["dates"], cpi["close"])}
    cpi_months = sorted(cpi_by_month)
    ref = next((cpi_by_month[m] for m in reversed(cpi_months) if m <= as_of), None)
    vals = []
    for d, p in zip(hist["dates"][max(0, end - 12 * years + 1): end + 1],
                    hist["close"][max(0, end - 12 * years + 1): end + 1]):
        c = cpi_by_month.get(d[:7]) or next((cpi_by_month[m] for m in reversed(cpi_months) if m <= d[:7]), None)
        if c and ref:
            vals.append(p * ref / c)
    return sum(vals) / len(vals) if vals else None


def trailing_avg_price(hist: dict, end_month: str, months: int = 12) -> float | None:
    """Average price over the months that produced the trailing earnings."""
    end = _month_index(hist["dates"], end_month)
    if end is None:
        return None
    vals = hist["close"][max(0, end - months + 1): end + 1]
    return sum(vals) / len(vals) if vals else None


def forward_price(forecast: dict) -> float | None:
    """Expected average price over the next 12 months: mean of the paths that are in
    the base case (scenarios.base_models: 'no change', futures curve, and only the models
    whose own backtest beat 'no change'). Old forecast files without that list fall back
    to 'no change' + futures, never to unvetted models."""
    if not forecast:
        return None
    m = forecast["models"]
    included = (forecast.get("scenarios") or {}).get("base_models") or ["random_walk", "futures"]
    avgs = []
    for name in included:
        if name == "futures":
            fut = [p["price"] for p in m.get("futures", {}).get("points", [])][:12]
            if fut:
                avgs.append(sum(fut) / len(fut))
            continue
        path = (m.get(name) or {}).get("mean")
        if name == "random_walk" and not path and forecast.get("spot"):
            path = [forecast["spot"]]
        if path:
            avgs.append(sum(path) / len(path))
    return sum(avgs) / len(avgs) if avgs else None


def deck_for(key: str, hist: dict, cpi: dict, as_of: str, forecast: dict | None) -> dict:
    lr = long_run_price(hist, cpi, as_of)
    end = _month_index(hist["dates"], as_of)
    spot = hist["close"][end] if end is not None else None
    return {
        "commodity": key,
        "spot": spot,
        "long_run": lr,
        "forward_12m": forward_price(forecast) if forecast else None,
        "cycle_premium": (spot / lr - 1) if spot and lr else None,
    }


# ---------------------------------------------------------------- earnings views

def _price_effect(rev: float, mix: dict, prices_from: dict, prices_to: dict) -> tuple[float, float]:
    """Revenue change when each commodity moves from prices_from to prices_to.
    Returns (delta_revenue, share_of_revenue_covered)."""
    delta, covered = 0.0, 0.0
    for key, share in mix.items():
        a, b = prices_from.get(key), prices_to.get(key)
        if share > 0 and a and b:
            delta += share * rev * (b / a - 1)
            covered += share
    return delta, covered


def production_change(ops: dict | None) -> tuple[float, str | None]:
    """Volume change implied by filing guidance (guided / last actual - 1), sanity-capped."""
    if not ops:
        return 0.0, None
    try:
        last, guided = float(ops.get("last_full_year_actual")), float(ops.get("guided_full_year"))
    except (TypeError, ValueError):
        return 0.0, None
    if last <= 0 or guided <= 0:
        return 0.0, None
    ratio = guided / last
    if not 0.5 <= ratio <= 1.5:          # likely a units/period mismatch: ignore
        return 0.0, None
    return ratio - 1, ops.get("quote")


def earnings_views(flows: dict, mix: dict, embedded: dict, long_run: dict, forward: dict,
                   vol_change: float = 0.0) -> dict:
    rev, ebitda, fcf = flows.get("revenue"), flows.get("ebitda"), flows.get("free_cash_flow")
    out = {"current": {"ebitda": ebitda, "fcf": fcf}}
    if rev is None or ebitda is None or not mix:
        return out
    d_norm, cov = _price_effect(rev, mix, embedded, long_run)
    d_fwd, _ = _price_effect(rev, mix, embedded, forward)
    norm_ebitda = ebitda + d_norm
    fwd_ebitda = (ebitda + d_fwd) * (1 + vol_change)
    out["normalised"] = {
        "ebitda": norm_ebitda,
        "fcf": fcf + d_norm * (1 - TAX_RATE) if fcf is not None else None,
        "revenue": rev + d_norm,
    }
    out["forward"] = {
        "ebitda": fwd_ebitda,
        "fcf": fcf + (fwd_ebitda - ebitda) * (1 - TAX_RATE) if fcf is not None else None,
        "revenue": (rev + d_fwd) * (1 + vol_change),
        "volume_change": vol_change,
    }
    out["mix_covered"] = cov
    return out


# ---------------------------------------------------------------- multiples & history

def multiples(views: dict, ev_usd: float | None, mcap_usd: float | None, fx: float) -> dict:
    def ev_x(e):
        return ev_usd / (e * fx) if ev_usd is not None and e and e > 0 else None

    def fy(f):
        return f * fx / mcap_usd if f is not None and mcap_usd else None

    out = {}
    for view in ("current", "normalised", "forward"):
        v = views.get(view)
        if v:
            out[view] = {"ev_to_ebitda": ev_x(v["ebitda"]), "fcf_yield": fy(v["fcf"]),
                         "ebitda": v["ebitda"], "fcf": v["fcf"]}
    return out


def history_percentile(current: float | None, past: list[float]) -> float | None:
    """Share of past fiscal-year EV/EBITDA readings that were BELOW today's (0 = cheapest ever)."""
    past = [p for p in past if p is not None and p > 0]
    if current is None or len(past) < 3:
        return None
    return sum(1 for p in past if p < current) / len(past)


def own_history_ev_ebitda(annual: list[dict], month_price: dict, fx: float, adr: int = 1) -> list[dict]:
    """EV/EBITDA at each fiscal year-end using that month's share price."""
    out = []
    for row in annual:
        y = row["period"]
        price = month_price.get(f"{y}-12") or month_price.get(f"{y}-11")
        sh, e = row.get("shares_outstanding"), row.get("ebitda")
        if not price or not sh or not e or e <= 0:
            continue
        nd = row.get("net_debt")
        if nd is None:
            nd = (row.get("total_debt") or 0) - (row.get("cash") or 0)
        ev = price * sh / adr + nd * fx
        out.append({"year": y, "ev_to_ebitda": ev / (e * fx)})
    return out


# ---------------------------------------------------------------- scores

def _band(x: float | None, points: list[tuple[float, float]]) -> float | None:
    """Piecewise-linear map through (x, score) points; clamps at the ends."""
    if x is None or (isinstance(x, float) and math.isnan(x)):
        return None
    pts = sorted(points)
    if x <= pts[0][0]:
        return pts[0][1]
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        if x <= x1:
            return y0 + (y1 - y0) * (x - x0) / (x1 - x0)
    return pts[-1][1]


EV_BANDS = [(4, 100), (6, 85), (8, 65), (12, 40), (18, 15), (25, 0)]
FCF_BANDS = [(-0.05, 0), (0, 10), (0.03, 35), (0.05, 55), (0.08, 80), (0.12, 100)]

VALUE_COMPONENTS = {
    # name: (weight, explanation)
    "normalised_ev_ebitda": (0.35, "EV/EBITDA at long-run commodity prices"),
    "forward_ev_ebitda": (0.25, "EV/EBITDA on next-12-month expected earnings"),
    "normalised_fcf_yield": (0.25, "Free-cash-flow yield at long-run prices"),
    "vs_own_history": (0.15, "Today's EV/EBITDA vs the company's own past year-ends"),
}
QUALITY_COMPONENTS = {
    # metric: (weight, higher_is_better) — ranked within the universe
    "normalised_net_debt_to_ebitda": (0.30, False),
    "ebitda_margin": (0.20, True),
    "fcf_margin": (0.20, True),
    "roe": (0.15, True),
    "revenue_cagr_3y": (0.15, True),
}


def value_score(mult: dict, hist_pct: float | None) -> dict:
    """Absolute (not relative) value score 0-100. Cheap means cheap, even if every peer is dear."""
    n, f = mult.get("normalised", {}), mult.get("forward", {})
    comps = {
        "normalised_ev_ebitda": _band(n.get("ev_to_ebitda"), EV_BANDS) if n.get("ebitda", 0) and n["ebitda"] > 0 else (0.0 if n else None),
        "forward_ev_ebitda": _band(f.get("ev_to_ebitda"), EV_BANDS) if f.get("ebitda", 0) and f["ebitda"] > 0 else (0.0 if f else None),
        "normalised_fcf_yield": _band(n.get("fcf_yield"), FCF_BANDS),
        "vs_own_history": 100 * (1 - hist_pct) if hist_pct is not None else None,
    }
    w = sum(VALUE_COMPONENTS[k][0] for k, v in comps.items() if v is not None)
    score = round(sum(VALUE_COMPONENTS[k][0] * v for k, v in comps.items() if v is not None) / w) if w >= 0.5 else None
    return {"score": score, "components": comps}


def quality_scores(rows: list[dict]) -> dict:
    """Percentile-rank quality metrics within the universe. rows: [{ticker, metric: value}]"""
    vals = {m: sorted(r[m] for r in rows if r.get(m) is not None) for m in QUALITY_COMPONENTS}
    out = {}
    for r in rows:
        comps, wsum, total = {}, 0.0, 0.0
        for m, (w, higher) in QUALITY_COMPONENTS.items():
            v = r.get(m)
            xs = vals[m]
            if v is None or not xs:
                continue
            p = sum(1 for x in xs if x < v) / max(len(xs) - 1, 1)
            p = p if higher else 1 - p
            comps[m] = p
            total += w * p
            wsum += w
        out[r["ticker"]] = {"score": round(100 * total / wsum) if wsum >= 0.5 else None, "components": comps}
    return out


def opportunity(quality: int | None, value: int | None) -> bool:
    return quality is not None and value is not None and quality >= OPPORTUNITY_QUALITY and value >= OPPORTUNITY_VALUE


def revalue(company: dict, forward_prices: dict) -> dict | None:
    """Recompute a company's forward EBITDA, multiples and value score with some
    commodities' forward prices replaced (scenario analysis). Uses the stored
    analysis, so it is instant and needs no network."""
    v = company.get("valuation")
    if not v or not v.get("decks"):
        return None
    mix = {k: s for k, s in (company.get("mix") or {}).items() if k in v["decks"]}
    long_run = {k: d["long_run"] for k, d in v["decks"].items()}
    forward = {k: d["forward_12m"] or d["spot"] for k, d in v["decks"].items()}
    forward.update({k: p for k, p in forward_prices.items() if k in forward})
    views = earnings_views(company["flows"], mix, v["embedded_prices"], long_run, forward,
                           v.get("production_change") or 0.0)
    mkt = company["market"]
    mult = multiples(views, mkt.get("ev_usd"), mkt.get("market_cap_usd"), company["fx_to_usd"])
    vs = value_score(mult, v.get("history_percentile"))
    return {"forward_ebitda": (views.get("forward") or {}).get("ebitda"),
            "forward_ev_to_ebitda": (mult.get("forward") or {}).get("ev_to_ebitda"),
            "value_score": vs["score"]}
