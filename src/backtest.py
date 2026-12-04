"""Strategy backtest: rebuild the screener at many past dates using only the data
available then, and measure what each rule's picks returned afterwards.

    python -m src.backtest            # monthly, 2017-01 .. 6 months ago (~3 min)

Point-in-time rules:
  - financials: only XBRL facts with a filing date on or before the month end
  - share prices, FX: that month's close
  - commodity long-run prices and forecasts: fitted only on prices up to that month
  - production guidance from filings is NOT used (not available historically)

Universe: the 31 live companies plus 14 backtest-only miners (src/universe.py
BACKTEST_ONLY) = 45. Each month is scored twice: within all 45 ("summary") and within
the 31 live companies only ("summary_core", what the live screener would have said).
Significance numbers that respect overlapping months come from src/backtest_stats.py.

Known biases (shown in the UI): the company list is today's list (survivorship: Yahoo
has no prices for delisted miners), and XBRL facts may include later restatements.
"""
import json
import os
import statistics
import sys
import time
import random
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from datetime import date

from src import backtest_stats, edgar, market
from src.config import PROCESSED_DIR
from src.forecast import time_travel
from src.fundamentals import ADR_RATIO, analyze, score_universe
from src.universe import BACKTEST_ADR_RATIO, COMMODITIES, backtest_company_list, company_list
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
    wide = os.environ.get("BACKTEST_UNIVERSE", "wide") != "core"
    tickers = [c["ticker"] for c in (backtest_company_list() if wide else company_list())]

    def fetch(t):
        try:
            return t, relevant_facts(edgar.get_company_facts(tmap[t]["cik"])), market.monthly_total_return_series(t)
        except Exception as e:   # unreachable source or delisted: skip, don't invent data
            print("  skip", t, e)
            return t, None, None

    with ThreadPoolExecutor(max_workers=6) as ex:
        for t, facts, pr in ex.map(fetch, tickers):
            if facts is not None and pr and pr.get("dates"):
                companies[t], prices[t] = facts, pr
    for ccy in ("CAD", "ZAR", "AUD", "BRL", "GBP"):
        try:
            fx[ccy] = market.monthly_total_return_series(f"{ccy}USD=X")
        except Exception:
            pass
    hist = {k: {"dates": h["dates"], "close": h["close"]}
            for k in COMMODITIES for h in [market.commodity_history(k)]}
    return {"companies": companies, "prices": prices, "fx": fx, "hist": hist,
            "cpi": market.fred_series("CPIAUCSL"), "core": [c["ticker"] for c in company_list()],
            "dgs10": _safe_fred("DGS10")}


def _safe_fred(sid: str) -> dict:
    try:
        return market.fred_series(sid)
    except Exception:
        return {"dates": [], "close": []}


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
    ADR_RATIO.update(BACKTEST_ADR_RATIO)   # backtest-only ADRs (e.g. BHP = 2 shares)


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
    core_set = set(ctx.get("core") or [])
    core_an = [a for a in analyses if a["ticker"] in core_set]
    # Scores within the 31 live companies only = what the live screener would have shown
    core_scores = {s["ticker"]: s for s in score_universe(core_an)} if len(core_an) >= 8 else {}
    try:   # implied commodity price vs that month's spot (src/implied.py), point-in-time
        from src import implied
        imp = implied.compute_universe(analyses)
    except Exception:
        imp = {}

    try:   # backbone + absolute price check (src/backbone.py); unit costs aren't point-in-time,
        from src import backbone  # so the low-price margin uses the EBITDA-margin test only
        ty = _at(ctx.get("dgs10") or {"dates": [], "close": []}, month)
        ty = ty / 100 if ty is not None else None
        bbs = {a["ticker"]: backbone.evaluate(a, ty, None) for a in analyses}
    except Exception:
        bbs = {}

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
                     "bb_strong": ((bbs.get(a["ticker"]) or {}).get("backbone") or {}).get("strong"),
                     "pc_strict": (((bbs.get(a["ticker"]) or {}).get("price_check") or {}).get("strict") or {}).get("score"),
                     "pc_middle": (((bbs.get(a["ticker"]) or {}).get("price_check") or {}).get("middle") or {}).get("score"),
                     "pc_today": (((bbs.get(a["ticker"]) or {}).get("price_check") or {}).get("today") or {}).get("score"),
                     "core": ({k: core_scores[a["ticker"]][k] for k in ("quality", "value", "score", "opportunity",
                                                                       "legacy_score", "legacy_opportunity")}
                              if a["ticker"] in core_scores else None),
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
    # Reliable & cheap (src/backbone.py): fixed-standard backbone + absolute price check
    "reliable_cheap": ("Reliable & cheap: strong backbone, cheap at 10-yr-average metal prices",
                       lambda r, rows: bool(r.get("bb_strong")) and (r.get("pc_strict") or 0) >= 65),
    "reliable_cheap_mid": ("Strong backbone, cheap at halfway metal prices",
                           lambda r, rows: bool(r.get("bb_strong")) and (r.get("pc_middle") or 0) >= 65),
    "cheap_today_only": ("Cheap at today's prices but NOT at 10-yr-average prices (cycle trap)",
                         lambda r, rows: (r.get("pc_today") or 0) >= 65 and (r.get("pc_strict") or 0) < 40),
    "strong_backbone": ("Strong backbone (any price)", lambda r, rows: bool(r.get("bb_strong"))),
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
                                   "excess": statistics.mean(rets) - statistics.mean(uni),
                                   "uni": statistics.mean(uni)})
            per_h[str(h)] = {
                "months_with_picks": len(series),
                "avg_return": statistics.mean(s["ret"] for s in series) if series else None,
                "median_return": statistics.median(s["ret"] for s in series) if series else None,
                "avg_excess_vs_universe": statistics.mean(s["excess"] for s in series) if series else None,
                "beat_universe_rate": (sum(s["excess"] > 0 for s in series) / len(series)) if series else None,
                "avg_picks": statistics.mean(s["n"] for s in series) if series else None,
                "positive_rate": (sum(s["ret"] > 0 for s in series) / len(series)) if series else None,
                # downside: periods in which the whole universe lost money — does the rule lose less?
                "down_market": (lambda d: {"n": len(d), "picks": statistics.mean(s["ret"] for s in d),
                                           "all": statistics.mean(s["uni"] for s in d)} if d else None)(
                    [s for s in series if s["uni"] < 0]),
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


def exit_rule_portfolios(results: list[dict], prices: dict, n_random: int = 0) -> dict:
    """$1,000 portfolio: buy every flagged company equally, sell by each rule, rebalance monthly.

    Months with no holdings stay in cash (0%). Also returns an all-companies benchmark.
    A stock that is sold is bought again only after a fresh flag (it must lose the flag first),
    so a sell is a real sell. With n_random > 0, also runs random sell rules (see below).
    """
    months = [r["month"] for r in results if not r.get("skipped")]
    by_month = {r["month"]: r["rows"] for r in results if not r.get("skipped")}
    rows = {(m, x["ticker"]): x for m, rs in by_month.items() for x in rs}
    _px = {}

    def px(t, m):
        if (t, m) not in _px:
            _px[(t, m)] = _at(prices[t], m, "adj")
        return _px[(t, m)]

    def simulate(rule, keep_path=True):
        val, peak_val, worst, pos, cash_months, trades, path = 1000.0, 1000.0, 0.0, {}, 0, 0, []
        blocked, pos_months = set(), 0
        for i, m in enumerate(months[:-1]):
            flagged = {x["ticker"] for x in by_month[m] if x["opportunity"]}
            for t in list(pos):
                p = px(t, m)
                if p is None:
                    continue
                pos[t] = max(pos[t], p)
                if rule(rows.get((m, t)), pos[t], p):
                    del pos[t]
                    blocked.add(t)
                    trades += 1
            blocked -= {t for t in blocked if t not in flagged}   # flag lost: may be bought on a new flag
            for t in flagged:
                if t not in pos and t not in blocked and px(t, m):
                    pos[t] = px(t, m)
            nxt = months[i + 1]
            rets = [px(t, nxt) / px(t, m) - 1 for t in pos if px(t, nxt) and px(t, m)]
            pos_months += len(pos)
            if rets:
                val *= 1 + sum(rets) / len(rets)
            else:
                cash_months += 1
            peak_val = max(peak_val, val)
            worst = min(worst, val / peak_val - 1)
            if keep_path:
                path.append({"month": nxt, "value": round(val, 2)})
        return {"final": val, "worst_drawdown": worst, "cash_months": cash_months, "sells": trades,
                "position_months": pos_months, "path": path}

    out = {k: {"label": label, **simulate(rule)} for k, (label, rule) in EXIT_RULES.items()}
    val, peak_val, worst, path = 1000.0, 1000.0, 0.0, []
    for i, m in enumerate(months[:-1]):
        nxt = months[i + 1]
        rets = [px(x["ticker"], nxt) / px(x["ticker"], m) - 1 for x in by_month[m]
                if px(x["ticker"], nxt) and px(x["ticker"], m)]
        val *= 1 + sum(rets) / len(rets)
        peak_val = max(peak_val, val)
        worst = min(worst, val / peak_val - 1)
        path.append({"month": nxt, "value": round(val, 2)})
    out["all_companies"] = {"label": "Own all companies equally (benchmark)", "final": val,
                            "worst_drawdown": worst, "cash_months": 0, "sells": 0, "path": path}
    res = {"start": months[0] if months else None, "end": months[-1] if months else None, "rules": out}
    if n_random and months:
        res["random_test"] = _random_exit_test(simulate, out, n_random)
    return res


def _random_exit_test(simulate, out: dict, n: int) -> dict:
    """Multiple-testing check for the sell rules: how often do RANDOM sells do as well?

    For each sell rule, run `n` random rules that sell each holding with the same monthly
    probability as that rule (its sells / position-months), same buying and re-buy rules.
    """
    hold = out["hold"]["final"]
    tested = [k for k in EXIT_RULES if k != "hold"]
    per_rule, finals_by_rule = {}, {}
    for j, k in enumerate(tested):
        prob = min(1.0, out[k]["sells"] / max(out[k]["position_months"], 1))
        rng = random.Random(1000 + j)
        finals = sorted(simulate(lambda r, peak, cur: rng.random() < prob, keep_path=False)["final"]
                        for _ in range(n))
        finals_by_rule[k] = finals
        per_rule[k] = {
            "sell_prob_per_month": round(prob, 4),
            "random_median": round(statistics.median(finals), 2),
            "random_p5": round(finals[int(0.05 * (n - 1))], 2),
            "random_p95": round(finals[int(0.95 * (n - 1))], 2),
            "random_beat_hold": round(sum(f > hold for f in finals) / n, 3),
            # share of random rules that did at least as well as the real rule (1-sided p)
            "p_vs_random": round(sum(f >= out[k]["final"] for f in finals) / n, 3),
        }
    best_k = max(tested, key=lambda k: out[k]["final"])
    best_real = out[best_k]["final"]
    # family-wise: in trial i, the best of the 5 random rules vs the best real rule
    # finals are sorted per rule, so pair them through a shuffle to keep trials independent
    rng = random.Random(99)
    shuffled = {k: rng.sample(finals_by_rule[k], n) for k in tested}
    fam = sum(max(shuffled[k][i] for k in tested) >= best_real for i in range(n))
    return {"n_random": n, "rules": per_rule, "best_rule": best_k,
            "p_best_of_random": round(fam / n, 3),
            "note": (f"{len(tested)} sell rules were tried on the same data. Random rules that sell each holding "
                     f"with the same monthly probability as a real rule: {round(100 * statistics.mean(per_rule[k]['random_beat_hold'] for k in tested))}% "
                     f"of them beat 'never sell'. The best of {len(tested)} random rules matched or beat the best real rule "
                     f"({best_k}) in {round(100 * fam / n)}% of {n} trials: that is the chance-level for picking a winner this way.")}


def _implied_test(results: list[dict]) -> dict | None:
    try:
        from src import implied
        return implied.backtest_test(results, HORIZONS)
    except Exception as e:
        return {"error": str(e)}


def _core_view(results: list[dict]) -> list[dict]:
    """The same months, scored within the live companies only (as the live screener would)."""
    out = []
    for r in results:
        rows = [{**x, **x["core"]} for x in r.get("rows", []) if x.get("core")]
        out.append({"month": r["month"], "n": len(rows), "rows": rows} if len(rows) >= 8
                   else {"month": r["month"], "n": len(rows), "skipped": True})
    return out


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
    summary = backtest_stats.add_stats(summarize(results))
    n_random = int(os.environ.get("BACKTEST_RANDOM_EXITS", "300"))
    exits = exit_rule_portfolios(results + recent, ctx["prices"], n_random=n_random)
    core_results, core_recent = _core_view(results), _core_view(recent)
    summary_core = backtest_stats.add_stats(summarize(core_results))
    exits_core = exit_rule_portfolios(core_results + core_recent, ctx["prices"])
    core = set(ctx["core"])
    universe = {"n_total": len(ctx["companies"]), "n_core": len(core & set(ctx["companies"])),
                "backtest_only": sorted(t for t in ctx["companies"] if t not in core),
                "not_available": ("Acquired/delisted miners (GG, KL, AUY, TRQ, GPL, SAND, SILV, GATO, PVG, TAHO) "
                                  "have no Yahoo price history, so they could not be added.")}
    OUT.write_text(json.dumps({
        "generated": date.today().isoformat(), "start": start, "end": end,
        "horizons": list(HORIZONS), "summary": summary, "exit_rules": exits,
        "universe": universe, "stats_note": backtest_stats.NOTE,
        "summary_core": {g: {"label": v["label"], "horizons": {h: {k: x for k, x in hv.items() if k != "series"}
                                                                for h, hv in v["horizons"].items()}}
                         for g, v in summary_core.items()},
        "exit_rules_core": {"start": exits_core["start"], "end": exits_core["end"],
                            "rules": {k: {kk: vv for kk, vv in r.items() if kk != "path"}
                                      for k, r in exits_core["rules"].items()}},
        "implied_test": _implied_test(results),
        "months": [{"month": r["month"], "n": r["n"],
                    "new_picks": [x["ticker"] for x in r.get("rows", []) if x["opportunity"]],
                    "legacy_picks": [x["ticker"] for x in r.get("rows", []) if x["legacy_opportunity"]]}
                   for r in results],
        "caveats": [
            f"Company list is today's companies: the {universe['n_core']} in the screener plus "
            f"{len(universe['backtest_only'])} other listed miners with SEC filings, backtest only "
            "(survivorship bias: miners acquired or delisted since 2017 have no price history here).",
            "Revenue mixes (which commodity each company sells) are today's rough estimates, applied to every year.",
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
