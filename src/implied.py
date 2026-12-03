"""What commodity price is already in the share price?

For each company we solve for the price of its MAIN commodity (largest share of
revenue) at which the company would trade at a "fair" EV/EBITDA, holding its
other commodities at today's spot price.

Model (deliberately simple, stated in the UI):

    EBITDA(p) = EBITDA_ttm
                + sum over OTHER commodities  share_k * revenue * (spot_k / trailing_k - 1)
                + share_main * revenue * (p / trailing_main - 1)

  i.e. the same linear sensitivity the rest of the app uses
  (c["sensitivity"]: EBITDA change per 10% price move = 10% of that commodity's revenue),
  with costs and volumes held at trailing levels. `trailing` is the average price over
  the 12 months that produced the trailing earnings (valuation.trailing_avg_price).

  Fair value: EV / EBITDA(p) = target multiple, where the target multiple is the
  company's OWN median year-end EV/EBITDA (valuation.own_history_ev_ebitda) when it has
  at least 4 years of history, otherwise the median of those own-history medians across
  its sector (precious-metal miners vs base-metal miners, royalty companies excluded).

  Solve:  p = trailing * (1 + (EV / (fx * M) - EBITDA_other_at_spot) / (share * revenue))

Guards: royalty/streaming companies, negative or missing EBITDA, a main commodity that
is under 30% of revenue, and answers outside 0.2x-5x spot are flagged as not meaningful
instead of printed.

Pure functions; `compute_universe` works on live analyses and on the backtest's
point-in-time analyses alike.
"""
import json
import statistics

from src.config import PROCESSED_DIR
from src.universe import COMMODITIES

ROYALTY = {"WPM", "FNV", "RGLD", "TFPM"}
PRECIOUS = {"gold", "silver", "platinum", "palladium"}
MIN_OWN_POINTS = 4
MIN_MAIN_SHARE = 0.30
LOW_X, HIGH_X = 0.2, 5.0          # implied price outside this band of spot -> not meaningful
MULTIPLE_RANGE = 0.20             # +/-20% on the target multiple gives the shown range
CLOSE = 0.10                      # within 10% counts as "close to"

CAVEATS = [
    "Linear model: costs and volumes held at trailing levels; only the commodity price moves EBITDA.",
    "The 'fair' multiple is a choice (own median year-end EV/EBITDA, or the sector median); "
    "the range shows the answer for a multiple 20% higher / lower.",
    "Revenue mix is approximate (not from segment data); by-products other than the main commodity are held at spot.",
    "Ignores growth projects, reserve life, debt maturities, jurisdiction risk and hedging — the market prices those too, "
    "so a gap vs spot is not by itself a buy or sell signal.",
]


def _sector(main: str) -> str:
    return "precious" if main in PRECIOUS else "base"


def _main_commodity(mix: dict) -> tuple[str | None, float]:
    mix = {k: v for k, v in (mix or {}).items() if v and v > 0}
    if not mix:
        return None, 0.0
    k = max(mix, key=mix.get)
    return k, mix[k]


def own_median_multiple(c: dict) -> tuple[float | None, int]:
    pts = [p["ev_to_ebitda"] for p in ((c.get("valuation") or {}).get("own_history") or [])
           if p.get("ev_to_ebitda") and 0 < p["ev_to_ebitda"] < 100]
    return (statistics.median(pts) if len(pts) >= MIN_OWN_POINTS else None), len(pts)


def sector_medians(companies: list[dict]) -> dict:
    """Median of own-history median EV/EBITDA, per sector (royalty companies excluded)."""
    by = {}
    for c in companies:
        if c.get("ticker") in ROYALTY:
            continue
        main, _ = _main_commodity(c.get("mix"))
        med, _ = own_median_multiple(c)
        if main and med:
            by.setdefault(_sector(main), []).append(med)
    return {s: {"median": statistics.median(v), "n": len(v)} for s, v in by.items() if len(v) >= 3}


def solve_price(ebitda_other_at_spot: float, main_revenue: float, trailing: float,
                ev_usd: float, fx: float, multiple: float) -> float | None:
    """Main-commodity price at which EV / EBITDA(p) = multiple."""
    if not (main_revenue and trailing and ev_usd and fx and multiple):
        return None
    target = ev_usd / (fx * multiple)          # fair EBITDA in reporting currency
    return trailing * (1 + (target - ebitda_other_at_spot) / main_revenue)


def _fmt_price(p: float, unit: str) -> str:
    per = (unit or "").split("/")[-1] if "/" in (unit or "") else ""
    s = f"${p:,.2f}" if p < 100 else f"${p:,.0f}"
    return f"{s}/{per}" if per else s


def _vs(a: float, b: float) -> str:
    g = a / b - 1
    if abs(g) <= CLOSE:
        return "close to"
    return f"{abs(g):.0%} {'below' if g < 0 else 'above'}"


def implied_for(c: dict, sectors: dict, spot_override: dict | None = None) -> dict:
    """Implied main-commodity price for one company analysis."""
    t = c.get("ticker")
    main, share = _main_commodity(c.get("mix"))
    v = c.get("valuation") or {}
    decks = v.get("decks") or {}
    out = {"ticker": t, "commodity": main, "label": COMMODITIES.get(main, {}).get("label") if main else None,
           "unit": COMMODITIES.get(main, {}).get("unit") if main else None, "meaningful": False,
           "implied_price": None, "reason": None}

    def nm(reason):
        out["reason"] = reason
        return out

    if not main:
        return nm("No commodity revenue mix on file.")
    deck = decks.get(main) or {}
    spot = (spot_override or {}).get(main) or deck.get("spot")
    trailing = (v.get("embedded_prices") or {}).get(main)
    long_run = deck.get("long_run")
    out.update({"spot": spot, "trailing_price": trailing, "long_run_price": long_run, "main_share": share})
    if t in ROYALTY:
        return nm("Royalty/streaming company: it has no mining costs and trades on very different multiples, "
                  "so a miner-style implied price is not meaningful.")
    flows, mkt = c.get("flows") or {}, c.get("market") or {}
    ebitda, rev, ev, fx = flows.get("ebitda"), flows.get("revenue"), mkt.get("ev_usd"), c.get("fx_to_usd")
    if ebitda is None or rev is None or ev is None or not fx:
        return nm("Missing trailing EBITDA, revenue or enterprise value.")
    if ebitda <= 0:
        return nm("Trailing EBITDA is negative or zero, so an EV/EBITDA-based implied price is not meaningful.")
    if share < MIN_MAIN_SHARE:
        return nm(f"{main.replace('_', ' ').capitalize()} is only ~{share:.0%} of revenue; no single commodity "
                  "drives the valuation enough for this to be meaningful.")
    if not spot or not trailing:
        return nm("No price history for the main commodity.")

    # other commodities moved from their trailing (in-earnings) price to spot
    ebitda_other = ebitda
    sens = {s["commodity"]: s["ebitda_change_per_10pct"] for s in (c.get("sensitivity") or [])}
    for k, sh in (c.get("mix") or {}).items():
        if k == main or not sh or sh <= 0:
            continue
        a = (v.get("embedded_prices") or {}).get(k)
        b = (spot_override or {}).get(k) or (decks.get(k) or {}).get("spot")
        if a and b:
            ebitda_other += sens.get(k, sh * rev * 0.10) * 10 * (b / a - 1)
    main_rev = sens.get(main, share * rev * 0.10) * 10
    if main_rev <= 0 or main_rev < 0.05 * abs(ebitda):
        return nm("Sensitivity to the main commodity is too small to solve for a price.")

    own, n_own = own_median_multiple(c)
    sec = sectors.get(_sector(main))
    if own:
        m, src = own, f"its own median at the last {n_own} year-ends"
        out["multiple_source"] = "own_history"
    elif sec:
        m = sec["median"]
        src = (f"the median of {sec['n']} {_sector(main)}-metal miners, as it has only {n_own} year-end(s) of its own history")
        out["multiple_source"] = "sector_median"
    else:
        return nm("No usable EV/EBITDA history for the company or its sector.")
    out.update({"multiple_used": m, "multiple_source_text": src,
                "current_ev_to_ebitda": ev / (ebitda * fx)})

    p = solve_price(ebitda_other, main_rev, trailing, ev, fx, m)
    lo = solve_price(ebitda_other, main_rev, trailing, ev, fx, m * (1 + MULTIPLE_RANGE))
    hi = solve_price(ebitda_other, main_rev, trailing, ev, fx, m * (1 - MULTIPLE_RANGE))
    out["implied_raw"] = p
    if out["multiple_source"] == "sector_median" and n_own:
        pts = [x["ev_to_ebitda"] for x in v.get("own_history") or [] if x.get("ev_to_ebitda") and 0 < x["ev_to_ebitda"] < 100]
        alt_m = statistics.median(pts)
        out["alt_own_short"] = {"years": n_own, "multiple": alt_m,
                                "implied_price": solve_price(ebitda_other, main_rev, trailing, ev, fx, alt_m)}
    if p is None:
        return nm("Could not solve.")
    if not LOW_X * spot <= p <= HIGH_X * spot:
        side = "below 0.2x" if p < LOW_X * spot else "above 5x"
        return nm(f"Solved price is {side} spot: the share price can't be explained by "
                  f"{main.replace('_', ' ')} alone under this simple model.")
    out.update({
        "meaningful": True, "implied_price": p, "implied_low": lo, "implied_high": hi,
        "implied_vs_spot_pct": p / spot - 1,
        "implied_vs_long_run_pct": p / long_run - 1 if long_run else None,
        "implied_vs_trailing_pct": p / trailing - 1,
    })
    unit, name = out["unit"], main.replace("_", " ")
    s = (f"The share price assumes {name} around {_fmt_price(p, unit)}, "
         f"{_vs(p, spot)} today's {_fmt_price(spot, unit)}")
    if long_run:
        lr = _vs(p, long_run)
        s += f" and {lr} its 10-year average ({_fmt_price(long_run, unit)} in today's dollars)"
    s += f", if it traded at {m:.1f}x EV/EBITDA, {src}."
    out["sentence"] = s
    g = p / spot - 1
    out["reading"] = (
        f"The market is pricing {name} well below spot: if prices hold, earnings would support a higher valuation "
        "than today's — or the market expects prices to fall." if g <= -0.20 else
        f"The share price needs {name} above today's price (or growth / cost cuts this model ignores) to look fairly valued."
        if g >= 0.20 else
        f"The share price is roughly consistent with today's {name} price.")
    return out


def compute_universe(companies: list[dict], spot_override: dict | None = None) -> dict:
    sectors = sector_medians(companies)
    return {c["ticker"]: implied_for(c, sectors, spot_override) for c in companies if c.get("ticker")}


# ---------------------------------------------------------------- live data helpers

def _load_companies() -> list[dict]:
    out = []
    for p in sorted((PROCESSED_DIR / "companies").glob("*.json")):
        try:
            out.append(json.loads(p.read_text()))
        except Exception:
            pass
    return out


def _live_spots() -> dict:
    """Latest daily spot per commodity from the commodity files (fresher than the monthly deck)."""
    out = {}
    for key in COMMODITIES:
        p = PROCESSED_DIR / "commodities" / f"{key}.json"
        try:
            s = json.loads(p.read_text()).get("spot")
            if s:
                out[key] = s
        except Exception:
            pass
    return out


def all_implied(commodity: str | None = None) -> dict:
    res = compute_universe(_load_companies(), _live_spots())
    rows = [r for r in res.values() if not commodity or r.get("commodity") == commodity]
    rows.sort(key=lambda r: (not r["meaningful"], r.get("implied_vs_spot_pct") or 0))
    return {"rows": rows, "caveats": CAVEATS,
            "method": "Price of the main commodity at which EV/EBITDA equals the company's own median "
                      "(or sector median), other commodities at spot, costs and volumes at trailing levels."}


def for_ticker(ticker: str) -> dict | None:
    res = compute_universe(_load_companies(), _live_spots())
    r = res.get(ticker.upper())
    if r is not None:
        r["caveats"] = CAVEATS
    return r


def screener_cols(r: dict | None) -> dict:
    """Small set of fields for screener rows."""
    r = r or {}
    return {"implied_commodity": r.get("commodity"), "implied_price": r.get("implied_price"),
            "implied_vs_spot_pct": r.get("implied_vs_spot_pct"),
            "implied_vs_long_run_pct": r.get("implied_vs_long_run_pct"),
            "implied_meaningful": bool(r.get("meaningful"))}


if __name__ == "__main__":
    import sys
    want = [a.upper() for a in sys.argv[1:]]
    for r in all_implied()["rows"]:
        if want and r["ticker"] not in want:
            continue
        if r["meaningful"]:
            print(f"{r['ticker']:5} {r['commodity']:9} implied {r['implied_price']:>9.2f} "
                  f"(range {r['implied_low']:.2f}-{r['implied_high']:.2f}) spot {r['spot']:>9.2f} "
                  f"LR {r['long_run_price'] or 0:>9.2f} trail {r['trailing_price']:>9.2f} "
                  f"vs spot {r['implied_vs_spot_pct']:+.0%} M {r['multiple_used']:.1f}x [{r['multiple_source']}] "
                  f"now {r['current_ev_to_ebitda']:.1f}x")
        else:
            print(f"{r['ticker']:5} {r['commodity'] or '-':9} n/m: {r['reason']}")


# ---------------------------------------------------------------- backtest test

def _ranks(xs: list[float]) -> list[float]:
    order = sorted(range(len(xs)), key=lambda i: xs[i])
    r = [0.0] * len(xs)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and xs[order[j + 1]] == xs[order[i]]:
            j += 1
        for k in range(i, j + 1):
            r[order[k]] = (i + j) / 2
        i = j + 1
    return r


def _spearman(a: list[float], b: list[float]) -> float | None:
    if len(a) < 5:
        return None
    ra, rb = _ranks(a), _ranks(b)
    ma, mb = statistics.mean(ra), statistics.mean(rb)
    num = sum((x - ma) * (y - mb) for x, y in zip(ra, rb))
    den = (sum((x - ma) ** 2 for x in ra) * sum((y - mb) ** 2 for y in rb)) ** 0.5
    return num / den if den else None


def backtest_test(months: list[dict], horizons=(6, 12)) -> dict:
    """Does a LOWER implied-vs-spot gap (market pricing a fall) predict HIGHER excess return?

    Each month: Spearman rank correlation between implied_gap and the forward return
    (cross-section, so it is relative to the universe). Negative = 'cheap' names did better.
    Months overlap, so the t-stat is only indicative (it overstates significance)."""
    out = {"label": "Rank correlation: implied-price gap vs later return (negative = names pricing in "
                    "a commodity fall did better)", "horizons": {}}
    for h in horizons:
        ics = []
        for m in months:
            if m.get("skipped"):
                continue
            pairs = [(r["implied_gap"], r[f"r{h}"]) for r in m["rows"]
                     if r.get("implied_gap") is not None and r.get(f"r{h}") is not None]
            ic = _spearman([p[0] for p in pairs], [p[1] for p in pairs])
            if ic is not None:
                ics.append({"month": m["month"], "ic": ic, "n": len(pairs)})
        vals = [x["ic"] for x in ics]
        sd = statistics.stdev(vals) if len(vals) > 2 else None
        out["horizons"][str(h)] = {
            "months": len(vals),
            "mean_ic": statistics.mean(vals) if vals else None,
            "share_negative": sum(v < 0 for v in vals) / len(vals) if vals else None,
            "naive_t": statistics.mean(vals) / (sd / len(vals) ** 0.5) if sd else None,
            "avg_names": statistics.mean(x["n"] for x in ics) if ics else None,
            "series": ics,
        }
    return out
