"""Strategy backtest: rebuild the screener at many past dates using only the data
available then, and measure what each rule's picks returned afterwards.

    python -m src.backtest            # monthly, 2017-01 .. 6 months ago (~3 min)

Point-in-time rules:
  - financials: only XBRL facts with a filing date on or before the month end
  - share prices, FX: that month's close
  - commodity long-run prices and forecasts: fitted only on prices up to that month
  - production guidance from filings is NOT used (not available historically)

Known biases (shown in the UI): the company list is today's list (survivorship),
and XBRL facts may include later restatements of the same period.
"""
import json
import os
import statistics
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from datetime import date

from src import edgar, market
from src.config import PROCESSED_DIR
from src.forecast import time_travel
from src.fundamentals import ADR_RATIO, analyze, score_universe
from src.universe import COMMODITIES, company_list
from src.xbrl import company_financials, filed_before, relevant_facts

OUT = PROCESSED_DIR / "backtest.json"
HORIZONS = (6, 12)
_CTX = {}


def _months(start: str, end: str) -> list[str]:
    y, m = int(start[:4]), int(start[5:7])
    out = []
    while f"{y}-{m:02d}" <= end:
        out.append(f"{y}-{m:02d}")
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def _add(month: str, k: int) -> str:
    y, m = int(month[:4]), int(month[5:7]) - 1 + k
    return f"{y + m // 12}-{m % 12 + 1:02d}"


def _month_end(month: str) -> str:
    import calendar
    y, m = int(month[:4]), int(month[5:7])
    return f"{month}-{calendar.monthrange(y, m)[1]:02d}"


def load_context() -> dict:
    """Everything the backtest needs, fetched once."""
    tmap = edgar.ticker_map()
    companies, prices, fx = {}, {}, {}
    for c in company_list():
        t = c["ticker"]
        try:
            companies[t] = relevant_facts(edgar.get_company_facts(tmap[t]["cik"]))
            prices[t] = market.monthly_total_return_series(t)
        except Exception as e:
            print("  skip", t, e)
    for ccy in ("CAD", "ZAR", "AUD", "BRL", "GBP"):
        try:
            fx[ccy] = market.monthly_total_return_series(f"{ccy}USD=X")
        except Exception:
            pass
    hist = {k: {"dates": h["dates"], "close": h["close"]}
            for k in COMMODITIES for h in [market.commodity_history(k)]}
    return {"companies": companies, "prices": prices, "fx": fx, "hist": hist,
            "cpi": market.fred_series("CPIAUCSL")}


def _at(series: dict, month: str, key: str = "close"):
    """Value at the last month <= month."""
    val = None
    for d, v in zip(series["dates"], series[key]):
        if d <= month:
            val = v
        else:
            break
    return val


def _forecasts_as_of(month: str, hist: dict) -> dict:
    out = {}
    for key, h in hist.items():
        dates = [d[:7] for d in h["dates"]]
        if month not in dates:
            continue
        months_back = len(dates) - 1 - dates.index(month)
        if months_back < 1:
            continue
        try:
            tt = time_travel(key, months_back)
            out[key] = {"models": {"arima": tt["models"]["arima"], "mean_reversion": tt["models"]["mean_reversion"],
                                   "futures": {"points": []}}}
        except Exception:
            pass
    return out


def _init(ctx):
    _CTX.update(ctx)


def evaluate_month(month: str) -> dict:
    ctx = _CTX
    cutoff = _month_end(month)
    hist = {k: {"dates": [d for d in h["dates"] if d[:7] <= month],
                "close": [c for d, c in zip(h["dates"], h["close"]) if d[:7] <= month]}
            for k, h in ctx["hist"].items()}
    forecasts = _forecasts_as_of(month, ctx["hist"])
    analyses = []
    for t, raw in ctx["companies"].items():
        pr = ctx["prices"][t]
        price = _at(pr, month)
        if price is None or pr["dates"][0] > month:
            continue
        try:
            fin = company_financials(t, filed_before(raw, cutoff))
            if not any(fin["metrics"]["revenue"]["annual"].values()):
                continue
            ccy = fin["currency"]
            fx = 1.0 if ccy == "USD" else _at(ctx["fx"][ccy], month) if ccy in ctx["fx"] else None
            if fx is None:
                continue
            last12 = [c for d, c in zip(pr["dates"], pr["close"]) if _add(month, -12) < d <= month]
            quote = {"price": price, "currency": "USD", "high_52w": max(last12), "low_52w": min(last12),
                     "drawdown_52w": price / max(last12) - 1, "drawdown_10y": None,
                     "monthly": {"dates": [d for d in pr["dates"] if d <= month],
                                 "close": [c for d, c in zip(pr["dates"], pr["close"]) if d <= month]},
                     "daily": {"dates": [], "close": []}}
            analyses.append(analyze(t, forecasts, fin=fin, quote=quote, fx=fx, as_of=month,
                                    commodity_hist=hist, cpi=ctx["cpi"]))
        except Exception:
            continue
    if len(analyses) < 8:
        return {"month": month, "n": len(analyses), "skipped": True}
    scores = {s["ticker"]: s for s in score_universe(analyses)}
    try:   # implied commodity price vs that month's spot (src/implied.py), point-in-time
        from src import implied
        imp = implied.compute_universe(analyses)
    except Exception:
        imp = {}

    def fwd(t, h):
        pr = ctx["prices"][t]
        a0, a1 = _at(pr, month, "adj"), None
        target = _add(month, h)
        if pr["dates"][-1] < target:
            return None
        a1 = _at(pr, target, "adj")
        return a1 / a0 - 1 if a0 and a1 else None

    rows = []
    for a in analyses:
        s = scores[a["ticker"]]
        rows.append({"ticker": a["ticker"], "quality": s["quality"], "value": s["value"], "score": s["score"],
                     "opportunity": s["opportunity"], "legacy_score": s["legacy_score"],
                     "legacy_opportunity": s["legacy_opportunity"],
                     "implied_gap": (imp.get(a["ticker"]) or {}).get("implied_vs_spot_pct"),
                     **{f"r{h}": fwd(a["ticker"], h) for h in HORIZONS}})
    return {"month": month, "n": len(rows), "rows": rows}


GROUPS = {
    "universe": ("All companies (equal weight)", lambda r, rows: True),
    "legacy": ("Old rule: score ≥ 60 and ≥ 25% below 52-week high", lambda r, rows: r["legacy_opportunity"]),
    "new": ("New rule: Quality ≥ 60 and Value ≥ 60", lambda r, rows: r["opportunity"]),
    "value_only": ("Value ≥ 60 (any quality)", lambda r, rows: r["value"] is not None and r["value"] >= 60),
    "quality_only": ("Quality ≥ 60 (any price)", lambda r, rows: r["quality"] is not None and r["quality"] >= 60),
    "top5_new": ("Top 5 by new combined score", lambda r, rows: r["ticker"] in
                 [x["ticker"] for x in sorted([x for x in rows if x["score"] is not None],
                                              key=lambda x: -x["score"])[:5]]),
    # Implied commodity price (src/implied.py): price the share price assumes vs that month's spot.
    "implied_cheap": ("Implied commodity price ≥ 20% below spot (market prices in a fall)",
                      lambda r, rows: r.get("implied_gap") is not None and r["implied_gap"] <= -0.20),
    "implied_dear": ("Implied commodity price ≥ 20% above spot (market needs a rise)",
                     lambda r, rows: r.get("implied_gap") is not None and r["implied_gap"] >= 0.20),
}


def summarize(months: list[dict]) -> dict:
    out = {}
    for g, (label, rule) in GROUPS.items():
        per_h = {}
        for h in HORIZONS:
            series = []
            for m in months:
                if m.get("skipped"):
                    continue
                picks = [r for r in m["rows"] if rule(r, m["rows"])]
                rets = [r[f"r{h}"] for r in picks if r[f"r{h}"] is not None]
                uni = [r[f"r{h}"] for r in m["rows"] if r[f"r{h}"] is not None]
                if rets and uni:
                    series.append({"month": m["month"], "ret": statistics.mean(rets), "n": len(rets),
                                   "excess": statistics.mean(rets) - statistics.mean(uni)})
            per_h[str(h)] = {
                "months_with_picks": len(series),
                "avg_return": statistics.mean(s["ret"] for s in series) if series else None,
                "median_return": statistics.median(s["ret"] for s in series) if series else None,
                "avg_excess_vs_universe": statistics.mean(s["excess"] for s in series) if series else None,
                "beat_universe_rate": (sum(s["excess"] > 0 for s in series) / len(series)) if series else None,
                "avg_picks": statistics.mean(s["n"] for s in series) if series else None,
                "positive_rate": (sum(s["ret"] > 0 for s in series) / len(series)) if series else None,
                "series": series,
            }
        out[g] = {"label": label, "horizons": per_h}
    return out


EXIT_RULES = {
    "hold": ("Never sell", lambda r, peak, cur: False),
    "flag_lost": ("Sell when the opportunity flag is lost (Quality or Value < 60)",
                  lambda r, peak, cur: r is not None and not r["opportunity"]),
    "value_40": ("Sell when Value < 40", lambda r, peak, cur: r is not None and r["value"] is not None and r["value"] < 40),
    "value_50": ("Sell when Value < 50", lambda r, peak, cur: r is not None and r["value"] is not None and r["value"] < 50),
    "quality_40": ("Sell when Quality < 40",
                   lambda r, peak, cur: r is not None and r["quality"] is not None and r["quality"] < 40),
    "trail_25": ("Sell after a 25% fall from the peak", lambda r, peak, cur: cur < peak * 0.75),
}


def exit_rule_portfolios(results: list[dict], prices: dict) -> dict:
    """$1,000 portfolio: buy every flagged company equally, sell by each rule, rebalance monthly.

    Months with no holdings stay in cash (0%). Also returns an all-companies benchmark.
    """
    months = [r["month"] for r in results if not r.get("skipped")]
    rows = {(r["month"], x["ticker"]): x for r in results if not r.get("skipped") for x in r["rows"]}

    def px(t, m):
        return _at(prices[t], m, "adj")

    def simulate(rule):
        val, peak_val, worst, pos, cash_months, trades, path = 1000.0, 1000.0, 0.0, {}, 0, 0, []
        for i, m in enumerate(months[:-1]):
            for t in list(pos):
                p = px(t, m)
                if p is None:
                    continue
                pos[t] = max(pos[t], p)
                if rule(rows.get((m, t)), pos[t], p):
                    del pos[t]
                    trades += 1
            for (mm, t), x in rows.items():
                if mm == m and x["opportunity"] and t not in pos and px(t, m):
                    pos[t] = px(t, m)
            nxt = months[i + 1]
            rets = [px(t, nxt) / px(t, m) - 1 for t in pos if px(t, nxt) and px(t, m)]
            if rets:
                val *= 1 + sum(rets) / len(rets)
            else:
                cash_months += 1
            peak_val = max(peak_val, val)
            worst = min(worst, val / peak_val - 1)
            path.append({"month": nxt, "value": round(val, 2)})
        return {"final": val, "worst_drawdown": worst, "cash_months": cash_months, "sells": trades, "path": path}

    out = {k: {"label": label, **simulate(rule)} for k, (label, rule) in EXIT_RULES.items()}
    val, peak_val, worst, path = 1000.0, 1000.0, 0.0, []
    for i, m in enumerate(months[:-1]):
        nxt = months[i + 1]
        rets = [px(t, nxt) / px(t, m) - 1 for (mm, t) in rows if mm == m and px(t, nxt) and px(t, m)]
        val *= 1 + sum(rets) / len(rets)
        peak_val = max(peak_val, val)
        worst = min(worst, val / peak_val - 1)
        path.append({"month": nxt, "value": round(val, 2)})
    out["all_companies"] = {"label": "Own all companies equally (benchmark)", "final": val,
                            "worst_drawdown": worst, "cash_months": 0, "sells": 0, "path": path}
    return {"start": months[0] if months else None, "end": months[-1] if months else None, "rules": out}


def _implied_test(results: list[dict]) -> dict | None:
    try:
        from src import implied
        return implied.backtest_test(results, HORIZONS)
    except Exception as e:
        return {"error": str(e)}


def run(start: str = "2017-01", end: str | None = None):
    t0 = time.time()
    today = date.today()
    end = end or _add(f"{today.year}-{today.month:02d}", -6)
    print("Loading data…")
    ctx = load_context()
    today_m = f"{today.year}-{today.month:02d}"
    # Score every month up to today: forward-return stats use months up to `end`,
    # the exit-rule portfolios use all of them.
    all_months = _months(start, today_m)
    print(f"Evaluating {len(all_months)} months…")
    workers = int(os.environ.get("BACKTEST_WORKERS", "0")) or None
    if workers == 1:   # small hosting plans: no extra processes, low memory
        _init(ctx)
        evaluated = [evaluate_month(m) for m in all_months]
    else:
        with ProcessPoolExecutor(max_workers=workers, initializer=_init, initargs=(ctx,)) as ex:
            evaluated = list(ex.map(evaluate_month, all_months))
    results = [r for r in evaluated if r["month"] <= end]
    recent = [r for r in evaluated if r["month"] > end]
    summary = summarize(results)
    exits = exit_rule_portfolios(results + recent, ctx["prices"])
    OUT.write_text(json.dumps({
        "generated": date.today().isoformat(), "start": start, "end": end,
        "horizons": list(HORIZONS), "summary": summary, "exit_rules": exits,
        "implied_test": _implied_test(results),
        "months": [{"month": r["month"], "n": r["n"],
                    "new_picks": [x["ticker"] for x in r.get("rows", []) if x["opportunity"]],
                    "legacy_picks": [x["ticker"] for x in r.get("rows", []) if x["legacy_opportunity"]]}
                   for r in results],
        "caveats": [
            "Company list is today's 31 companies (survivorship bias).",
            "XBRL facts can include later restatements of past periods.",
            "Production guidance from filings is not used in the backtest.",
            "Returns are dividend-adjusted monthly closes; no trading costs or taxes.",
            "Months overlap (a 12-month return starts every month), so results are not independent.",
            "Several sell rules were compared on the same data; the best one is likely overstated.",
            "No trading costs or taxes: rules that trade often look better than they would be.",
        ],
    }, default=str))
    print(f"Done in {time.time() - t0:.0f}s -> {OUT}")
    return summary


if __name__ == "__main__":
    run(*sys.argv[1:3])
