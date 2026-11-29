"""Deterministic fundamental analysis: ratios, valuation, commodity sensitivity,
next-period estimates and a transparent screening score.

All arithmetic lives here (never in the LLM).
"""
from src import market, valuation
from src.universe import COMMODITIES, get_company
from src.xbrl import company_financials, to_table

# NYSE ADRs that represent more than one ordinary share (ADR ratio).
ADR_RATIO = {"SBSW": 4, "DRD": 10}

FLOW = ["revenue", "cost_of_sales", "gross_profit", "operating_income", "ebit", "ebitda", "pretax_income",
        "interest_expense", "net_income", "dna", "operating_cash_flow", "capex", "free_cash_flow",
        "dividends_paid"]


def _safe_div(a, b):
    if a is None or b in (None, 0):
        return None
    return a / b


def _ttm(quarterly: dict, annual: dict) -> tuple[dict, str]:
    """Trailing-twelve-month flows when 4 consecutive quarters exist, else latest FY."""
    qkeys = [k for k, v in quarterly.items() if "revenue" in v]
    latest_fy = max((k for k, v in annual.items() if "revenue" in v), default=None)
    if len(qkeys) >= 4:
        last4 = qkeys[-4:]
        y, q = int(last4[-1][:4]), int(last4[-1][-1])
        expected = []
        for _ in range(4):
            expected.append(f"{y}Q{q}")
            q -= 1
            if q == 0:
                y, q = y - 1, 4
        if sorted(expected) == sorted(last4) and (latest_fy is None or last4[-1][:4] >= latest_fy):
            row, fallbacks = {}, []
            for m in FLOW:
                vals = [quarterly[k].get(m) for k in last4]
                if all(v is not None for v in vals):
                    row[m] = sum(vals)
                elif latest_fy and annual[latest_fy].get(m) is not None:
                    row[m] = annual[latest_fy][m]
                    fallbacks.append(m)
            label = f"TTM to {last4[-1]}"
            if fallbacks:
                label += f" (FY{latest_fy} used for: {', '.join(fallbacks)})"
            return row, label
    return (dict(annual[latest_fy]) if latest_fy else {}), f"FY{latest_fy}"


def _latest_balance(quarterly: dict, annual: dict) -> tuple[dict, str]:
    keys = [k for k, v in quarterly.items() if "total_assets" in v]
    akeys = [k for k, v in annual.items() if "total_assets" in v]
    if keys and (not akeys or keys[-1][:4] >= akeys[-1]):
        return quarterly[keys[-1]], keys[-1]
    return (annual[akeys[-1]], f"FY{akeys[-1]}") if akeys else ({}, "")


def _cagr(series: list[float], years: int):
    if len(series) <= years or series[-1 - years] in (None, 0) or series[-1] is None:
        return None
    a, b = series[-1 - years], series[-1]
    if a <= 0 or b <= 0:
        return None
    return (b / a) ** (1 / years) - 1


def _end_month(label: str) -> str | None:
    """'TTM to 2026Q3' -> '2026-09', 'FY2025' -> '2025-12'."""
    import re
    if m := re.search(r"(\d{4})Q([1-4])", label):
        return f"{m.group(1)}-{int(m.group(2)) * 3:02d}"
    if m := re.search(r"FY(\d{4})", label):
        return f"{m.group(1)}-12"
    return None


def analyze(ticker: str, commodity_forecasts: dict | None = None, *, fin: dict | None = None,
            quote: dict | None = None, fx: float | None = None, as_of: str | None = None,
            commodity_hist: dict | None = None, cpi: dict | None = None, ops: dict | None = None) -> dict:
    """Full analysis of one company.

    Live use passes only `commodity_forecasts` (+ hist/cpi/ops). The backtest passes
    point-in-time `fin`, `quote`, `fx` and `as_of` so nothing from the future leaks in.
    """
    company = get_company(ticker) or {"ticker": ticker.upper(), "name": ticker.upper(), "country": "", "mix": {}}
    fin = fin or company_financials(ticker)
    annual = to_table(fin, "annual")
    quarterly = to_table(fin, "quarterly")
    ccy = fin["currency"]
    fx = fx if fx is not None else market.fx_to_usd(ccy)

    flows, flows_label = _ttm(quarterly, annual)
    bal, bal_label = _latest_balance(quarterly, annual)

    quote = quote or market.stock_quote(ticker)
    price = quote["price"]
    shares = bal.get("shares_outstanding")
    if not shares:
        # fall back to the latest share count anywhere in the history
        for row in reversed(list(quarterly.values()) + list(annual.values())):
            if row.get("shares_outstanding"):
                shares = row["shares_outstanding"]
                break
    adr = ADR_RATIO.get(ticker.upper(), 1)
    mcap_usd = price * shares / adr if price and shares else None

    def usd(v):
        return v * fx if v is not None else None

    debt = bal.get("total_debt")
    cash = bal.get("cash")
    net_debt = (debt or 0) - (cash or 0) if (debt is not None or cash is not None) else None
    ev_usd = mcap_usd + usd(net_debt) if mcap_usd is not None and net_debt is not None else None

    rev, ebitda, ni, fcf = flows.get("revenue"), flows.get("ebitda"), flows.get("net_income"), flows.get("free_cash_flow")
    ratios = {
        "gross_margin": _safe_div(flows.get("gross_profit"), rev),
        "ebitda_margin": _safe_div(ebitda, rev),
        "net_margin": _safe_div(ni, rev),
        "fcf_margin": _safe_div(fcf, rev),
        "roe": _safe_div(ni, bal.get("equity")),
        "current_ratio": _safe_div(bal.get("current_assets"), bal.get("current_liabilities")),
        "debt_to_equity": _safe_div(debt, bal.get("equity")),
        "net_debt_to_ebitda": _safe_div(net_debt, ebitda) if ebitda and ebitda > 0 else None,
        "pe": _safe_div(mcap_usd, usd(ni)) if ni and ni > 0 else None,
        "ev_to_ebitda": _safe_div(ev_usd, usd(ebitda)) if ebitda and ebitda > 0 else None,
        "fcf_yield": _safe_div(usd(fcf), mcap_usd),
        "price_to_book": _safe_div(mcap_usd, usd(bal.get("equity"))),
    }

    years = [y for y, r in annual.items() if "revenue" in r]
    rev_series = [annual[y]["revenue"] for y in years]
    growth = {
        "revenue_yoy": _cagr(rev_series, 1),
        "revenue_cagr_3y": _cagr(rev_series, 3),
    }

    # --- commodity sensitivity (pre-tax, costs held constant) ---
    sensitivity = []
    for key, share in (company.get("mix") or {}).items():
        if share <= 0 or rev is None:
            continue
        d_ebitda = share * rev * 0.10
        sensitivity.append({
            "commodity": key,
            "label": COMMODITIES[key]["label"],
            "revenue_share": share,
            "ebitda_change_per_10pct": d_ebitda,
            "ebitda_change_pct": _safe_div(d_ebitda, ebitda) if ebitda and ebitda > 0 else None,
        })

    scenarios = None
    next_period = None
    if commodity_forecasts and rev is not None and ebitda is not None and company.get("mix"):
        scenarios = {}
        for case in ("bear", "base", "bull"):
            d_rev = 0.0
            for key, share in company["mix"].items():
                fc = commodity_forecasts.get(key)
                if fc and fc.get("spot"):
                    d_rev += share * rev * (fc["scenarios"][case] / fc["spot"] - 1)
            est_ebitda = (ebitda or 0) + d_rev
            scenarios[case] = {
                "revenue": rev + d_rev,
                "ebitda": est_ebitda,
                "ev_to_ebitda": _safe_div(ev_usd, usd(est_ebitda)) if est_ebitda > 0 else None,
            }
        next_period = _next_period_estimate(quarterly, company["mix"], commodity_forecasts)

    valuation_info = None
    if commodity_hist and cpi:
        valuation_info = _valuation(company, flows, flows_label, annual, quote, fx, ev_usd, mcap_usd, net_debt,
                                    commodity_hist, cpi, commodity_forecasts or {}, ops, as_of)

    flags = _flags(ratios, growth, quote, annual)
    if valuation_info and valuation_info.get("cycle_premium") is not None \
            and valuation_info["cycle_premium"] > valuation.CYCLE_WARNING:
        flags.append({"type": "watch", "text": f"Earnings ride a peak: its commodities are "
                      f"{valuation_info['cycle_premium']:.0%} above long-run prices"})

    def table_rows(tbl):
        return [{"period": p, **row} for p, row in tbl.items()]

    return {
        "ticker": company["ticker"],
        "name": company["name"],
        "sec_name": fin["sec_name"],
        "country": company["country"],
        "cik": fin["cik"],
        "taxonomy": fin["taxonomy"],
        "currency": ccy,
        "fx_to_usd": fx,
        "mix": company.get("mix", {}),
        "flows_basis": flows_label,
        "balance_basis": bal_label,
        "flows": flows,
        "balance": bal,
        "market": {
            "price": price, "currency": quote["currency"], "market_cap_usd": mcap_usd, "ev_usd": ev_usd,
            "high_52w": quote["high_52w"], "low_52w": quote["low_52w"],
            "drawdown_52w": quote["drawdown_52w"], "drawdown_10y": quote["drawdown_10y"],
            "shares": shares, "adr_ratio": adr,
        },
        "price_history": quote["monthly"],
        "ratios": ratios,
        "growth": growth,
        "sensitivity": sensitivity,
        "scenarios": scenarios,
        "next_period": next_period,
        "flags": flags,
        "valuation": valuation_info,
        "annual": table_rows(annual),
        "quarterly": table_rows(quarterly),
        "sources": {m: d["concepts"] for m, d in fin["metrics"].items()},
    }


def _valuation(company, flows, flows_label, annual, quote, fx, ev_usd, mcap_usd, net_debt,
               commodity_hist, cpi, forecasts, ops, as_of):
    """Normalised and forward valuation, own-history comparison and the value score."""
    from datetime import date
    mix = {k: v for k, v in (company.get("mix") or {}).items() if v > 0 and k in commodity_hist}
    as_of = as_of or date.today().isoformat()[:7]
    end_m = _end_month(flows_label) or as_of
    decks = {k: valuation.deck_for(k, commodity_hist[k], cpi, as_of, forecasts.get(k)) for k in mix}
    embedded = {k: valuation.trailing_avg_price(commodity_hist[k], end_m) for k in mix}
    long_run = {k: d["long_run"] for k, d in decks.items()}
    forward = {k: d["forward_12m"] or d["spot"] for k, d in decks.items()}
    vol, vol_quote = valuation.production_change(ops)
    views = valuation.earnings_views(flows, mix, embedded, long_run, forward, vol)
    mult = valuation.multiples(views, ev_usd, mcap_usd, fx)

    months = quote.get("monthly") or {"dates": [], "close": []}
    month_price = {d[:7]: c for d, c in zip(months["dates"], months["close"]) if d[:7] <= as_of}
    past = valuation.own_history_ev_ebitda(
        [{"period": p, **r} for p, r in (annual.items() if isinstance(annual, dict) else annual)
         if p < as_of[:4]], month_price, fx, ADR_RATIO.get(company["ticker"], 1))
    cur_ev = (mult.get("current") or {}).get("ev_to_ebitda")
    hist_pct = valuation.history_percentile(cur_ev, [p["ev_to_ebitda"] for p in past])
    vs = valuation.value_score(mult, hist_pct)

    total_share = sum(mix.values())
    prem = [(mix[k], d["cycle_premium"]) for k, d in decks.items() if d["cycle_premium"] is not None]
    cycle = sum(w * p for w, p in prem) / sum(w for w, _ in prem) if prem else None
    n_ebitda = (views.get("normalised") or {}).get("ebitda")
    return {
        "as_of": as_of,
        "earnings_period_end": end_m,
        "decks": decks,
        "embedded_prices": embedded,
        "views": views,
        "multiples": mult,
        "own_history": past,
        "history_percentile": hist_pct,
        "value_score": vs["score"],
        "value_components": vs["components"],
        "cycle_premium": cycle,
        "mix_covered": total_share,
        "normalised_net_debt_to_ebitda": _norm_leverage(net_debt, n_ebitda),
        "production_change": vol,
        "production_evidence": vol_quote,
        "ops": ops,
        "assumptions": "Costs held constant when prices change; EBITDA scales with volume; 30% tax on "
                       "EBITDA changes for free cash flow; long-run price = 10-year average in today's dollars.",
    }


def _norm_leverage(net_debt, n_ebitda):
    """Net debt / normalised EBITDA. Debt with no normalised profit counts as very high (99×)."""
    if net_debt is None or n_ebitda is None:
        return None
    if n_ebitda > 0:
        return net_debt / n_ebitda
    return 99.0 if net_debt > 0 else 0.0


def _quarter_avg(dates, closes, year: int, q: int):
    months = {f"{year}-{m:02d}" for m in range(3 * q - 2, 3 * q + 1)}
    vals = [c for d, c in zip(dates, closes) if d[:7] in months]
    return sum(vals) / len(vals) if vals else None


def _next_period_estimate(quarterly: dict, mix: dict, forecasts: dict):
    """Price-effect-only estimate of next quarter's revenue.

    revenue_next ≈ revenue_last × Σ share × (avg price next Q / avg price last Q)
    Volumes, grades and costs are assumed unchanged — that's the honest limit.
    """
    qkeys = [k for k, v in quarterly.items() if "revenue" in v]
    if not qkeys:
        return None
    last = qkeys[-1]
    y, q = int(last[:4]), int(last[-1])
    ny, nq = (y + 1, 1) if q == 4 else (y, q + 1)
    ratio = 0.0
    used = []
    covered = 0.0
    for key, share in mix.items():
        fc = forecasts.get(key)
        if not fc or "history" not in fc:
            continue
        h = fc["history"]
        p_last = _quarter_avg(h["dates"], h["close"], y, q)
        months = [f"{ny}-{m:02d}" for m in range(3 * nq - 2, 3 * nq + 1)]
        # realised months from history, remaining months from the ARIMA path
        path = dict(zip(h["dates"], h["close"]))
        path = {d[:7]: v for d, v in path.items()}
        ar = fc["models"]["arima"]
        path.update({m: v for m, v in zip(ar["months"], ar["mean"]) if m not in path})
        nxt = [path[m] for m in months if m in path]
        if not p_last or not nxt:
            continue
        p_next = sum(nxt) / len(nxt)
        ratio += share * (p_next / p_last)
        covered += share
        used.append({"commodity": key, "last_q_avg": p_last, "next_q_avg": p_next, "share": share})
    if not used:
        return None
    ratio += (1 - covered)  # untracked revenue assumed flat
    rev_last = quarterly[last]["revenue"]
    return {
        "last_period": last,
        "next_period": f"{ny}Q{nq}",
        "last_revenue": rev_last,
        "estimated_revenue": rev_last * ratio,
        "price_effect_pct": ratio - 1,
        "inputs": used,
        "method": "Price effect only: last quarter revenue scaled by the change in average "
                  "commodity prices (realised months + ARIMA path). Volumes and costs held flat.",
    }


def _flags(ratios: dict, growth: dict, quote: dict, annual: dict) -> list[dict]:
    flags = []
    nde = ratios.get("net_debt_to_ebitda")
    if nde is not None and nde < 0:
        flags.append({"type": "good", "text": "Net cash balance sheet"})
    elif nde is not None and nde > 3:
        flags.append({"type": "bad", "text": f"High leverage: net debt is {nde:.1f}× EBITDA"})
    fcfs = [r.get("free_cash_flow") for r in annual.values() if r.get("free_cash_flow") is not None]
    if len(fcfs) >= 2 and fcfs[-1] < 0 and fcfs[-2] < 0:
        flags.append({"type": "bad", "text": "Negative free cash flow two years running"})
    elif fcfs and fcfs[-1] > 0:
        flags.append({"type": "good", "text": "Positive free cash flow"})
    em = ratios.get("ebitda_margin")
    if em is not None and em > 0.4:
        flags.append({"type": "good", "text": f"High EBITDA margin ({em:.0%})"})
    cr = ratios.get("current_ratio")
    if cr is not None and cr < 1:
        flags.append({"type": "bad", "text": f"Current ratio below 1 ({cr:.2f})"})
    dd = quote.get("drawdown_52w")
    if dd is not None and dd < -0.3:
        flags.append({"type": "watch", "text": f"Share price {dd:.0%} below its 52-week high"})
    g = growth.get("revenue_yoy")
    if g is not None and g < -0.15:
        flags.append({"type": "bad", "text": f"Revenue fell {g:.0%} last year"})
    return flags


# --- screening across the universe -------------------------------------------------

SCORE_COMPONENTS = {
    # metric: (weight, higher_is_better)
    "net_debt_to_ebitda": (0.20, False),
    "ebitda_margin": (0.15, True),
    "fcf_margin": (0.15, True),
    "roe": (0.10, True),
    "ev_to_ebitda": (0.15, False),
    "fcf_yield": (0.15, True),
    "revenue_cagr_3y": (0.10, True),
}


def score_universe(analyses: list[dict]) -> list[dict]:
    """Quality (relative) + Value (absolute, through-the-cycle) and the opportunity rule.

    Also returns the legacy single score so the backtest can compare old vs new rules.
    """
    legacy = {r["ticker"]: r for r in legacy_score_universe(analyses)}
    rows = []
    for a in analyses:
        v = a.get("valuation") or {}
        rows.append({"ticker": a["ticker"],
                     "normalised_net_debt_to_ebitda": v.get("normalised_net_debt_to_ebitda",
                                                            a["ratios"].get("net_debt_to_ebitda")),
                     "ebitda_margin": a["ratios"].get("ebitda_margin"),
                     "fcf_margin": a["ratios"].get("fcf_margin"),
                     "roe": a["ratios"].get("roe"),
                     "revenue_cagr_3y": a["growth"].get("revenue_cagr_3y")})
    q = valuation.quality_scores(rows)
    out = []
    for a in analyses:
        v = a.get("valuation") or {}
        qs, vs = q[a["ticker"]]["score"], v.get("value_score")
        combined = round((qs + vs) / 2) if qs is not None and vs is not None else None
        out.append({
            "ticker": a["ticker"],
            "quality": qs, "quality_components": q[a["ticker"]]["components"],
            "value": vs, "value_components": v.get("value_components"),
            "score": combined,
            "opportunity": valuation.opportunity(qs, vs),
            "legacy_score": legacy[a["ticker"]]["score"],
            "legacy_opportunity": legacy[a["ticker"]]["opportunity"],
            "components": q[a["ticker"]]["components"],
        })
    return out


def legacy_score_universe(analyses: list[dict]) -> list[dict]:
    """Percentile-rank each metric within the universe and combine into 0-100.

    Transparent by design: every component and weight is shown in the UI.
    """
    values = {m: [] for m in SCORE_COMPONENTS}
    for a in analyses:
        for m in SCORE_COMPONENTS:
            v = a["growth"].get(m) if m in a["growth"] else a["ratios"].get(m)
            if v is not None:
                values[m].append(v)

    def pct_rank(m, v, higher):
        xs = sorted(values[m])
        if not xs:
            return None
        below = sum(1 for x in xs if x < v)
        p = below / max(len(xs) - 1, 1)
        return p if higher else 1 - p

    rows = []
    for a in analyses:
        comps, wsum, total = {}, 0.0, 0.0
        for m, (w, higher) in SCORE_COMPONENTS.items():
            v = a["growth"].get(m) if m in a["growth"] else a["ratios"].get(m)
            if v is None:
                continue
            p = pct_rank(m, v, higher)
            comps[m] = p
            total += w * p
            wsum += w
        score = round(100 * total / wsum) if wsum >= 0.5 else None
        dd = a["market"].get("drawdown_52w")
        opportunity = score is not None and score >= 60 and dd is not None and dd <= -0.25
        rows.append({"ticker": a["ticker"], "score": score, "components": comps, "opportunity": opportunity})
    return rows
