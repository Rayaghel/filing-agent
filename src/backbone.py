"""Reliable and cheap: a strong backbone, at a price that is cheap on absolute terms.

Two scores per company, both on FIXED standards (not ranked against peers, so the
"best of an expensive bunch" does not pass just for being the least bad):

BACKBONE (0-100): can this company be relied on through a bad patch?
  - Balance sheet (30%): net debt / EBITDA with metals at their 10-year average price.
  - Survives low prices (30%): cost margin if metals fall back to their 10-year average
    (AISC / C1 from the filings when parsed, else EBITDA margin at those prices).
  - Track record (25%): share of the last 8 years with positive free cash flow and profit.
  - Share discipline (15%): growth in share count over 5 years (dilution, including
    share-funded takeovers).

PRICE CHECK (0-100): is the stock cheap — on what metal prices?
  - EV / EBITDA (60%) and free-cash-flow yield minus the 10-year US Treasury yield (40%),
    each computed at three assumptions for the "normal" metal price:
      strict  = metals at their 10-year inflation-adjusted average (the default)
      middle  = halfway between that average and today's price
      today   = today's prices (what most screens use; flattered at a price peak)
  - Buy-below price: the share price at which EV / EBITDA would be 6x at those prices.

MARKET TEMPERATURE: is the whole market inflated? Miners' multiples today vs their own
year-end history, how far metal prices sit above their long-run average, and the broad US
stock market's value vs GDP (FRED).

This describes value and resilience today. It is not a forecast: in this app's backtest,
cheapness has not reliably beaten simply owning every miner (see the backtest page).
"""
import json
import statistics

from src.config import PROCESSED_DIR
from src.valuation import _band

COMPANIES = PROCESSED_DIR / "companies"
CHEAP_MULTIPLE = 6.0
STRONG, ADEQUATE = 65, 50
FLOOR = 35                       # no resilience test below this for a "Strong" backbone
CORE = ("balance_sheet", "low_price_margin", "track_record")
CHEAP = 65
SETTINGS = {
    "strict": "Metals at their 10-year inflation-adjusted average",
    "middle": "Metals halfway between their 10-year average and today",
    "today": "Metals at today's prices",
}
WEIGHTS = {"balance_sheet": 0.30, "low_price_margin": 0.30, "track_record": 0.25, "share_discipline": 0.15}
LABELS = {"balance_sheet": "Balance sheet", "low_price_margin": "Survives low metal prices",
          "track_record": "Track record", "share_discipline": "Share discipline"}


def _f(x):
    return None if x is None else float(x)


# ---------------------------------------------------------------- backbone

def _balance_sheet(c: dict) -> dict:
    v = c.get("valuation") or {}
    views = v.get("views") or {}
    n_ebitda = (views.get("normalised") or {}).get("ebitda")
    nd = (c.get("balance") or {}).get("net_debt")
    lev = v.get("normalised_net_debt_to_ebitda")
    cr = (c.get("ratios") or {}).get("current_ratio")
    if nd is not None and nd <= 0:
        s, txt = 100.0, "Net cash: no net debt"
    elif lev is not None and n_ebitda and n_ebitda > 0:
        s = _band(lev, [(0, 100), (1, 75), (2, 45), (3, 20), (4, 0)])
        txt = f"Net debt {lev:.1f}x EBITDA at long-run metal prices"
    elif nd is not None and nd > 0 and n_ebitda is not None and n_ebitda <= 0:
        s, txt = 0.0, "Net debt and no EBITDA at long-run metal prices"
    else:
        lev = (c.get("ratios") or {}).get("net_debt_to_ebitda")
        if lev is None:
            return {"score": None, "text": "No balance-sheet data"}
        s = _band(lev, [(0, 100), (1, 75), (2, 45), (3, 20), (4, 0)])
        txt = f"Net debt {lev:.1f}x EBITDA (today's earnings)"
    if cr is not None and cr < 1.0:
        s = min(s, 50.0)
        txt += f"; current ratio {cr:.2f} (short-term bills exceed short-term assets)"
    return {"score": round(s), "text": txt}


def _low_price_margin(c: dict, cost: dict | None) -> dict:
    """Stricter of (a) the unit-cost margin at the 10-year average price and (b) the company-wide
    EBITDA margin at those prices. (a) alone flatters: C1 excludes sustaining capital and counts
    by-product credits at today's prices; (b) catches overheads, royalties and the whole mix."""
    parts = []
    if cost and cost.get("status") == "ok" and cost.get("margin_at_long_run") is not None:
        m = cost["margin_at_long_run"]
        parts.append((_band(m, [(-0.15, 0), (0, 25), (0.15, 55), (0.30, 80), (0.50, 100)]), m,
                      f"{cost.get('basis', 'unit cost')} {cost['cost']:,.{0 if abs(cost['cost']) >= 100 else 2}f} {cost.get('unit', '')} leaves a "
                      f"{m:+.0%} margin at the 10-year average {cost.get('commodity')} price"))
    views = ((c.get("valuation") or {}).get("views") or {}).get("normalised") or {}
    e, r = views.get("ebitda"), views.get("revenue")
    if e is not None and r:
        m = e / r
        parts.append((0.0 if m <= 0 else _band(m, [(0, 10), (0.15, 40), (0.30, 70), (0.45, 100)]), m,
                      f"company-wide EBITDA margin {m:.0%} with metals at their 10-year averages"))
    if not parts:
        return {"score": None, "text": "No margin data at long-run prices"}
    s, m, txt = min(parts, key=lambda x: x[0])
    other = [x[2] for x in parts if x[2] != txt]
    return {"score": round(s), "value": m,
            "text": txt[0].upper() + txt[1:] + (f" (stricter of two tests; the other: {other[0]})" if other else "")}


def _annual(c: dict) -> list[dict]:
    rows = c.get("annual") or []
    return [r for r in rows if str(r.get("period", ""))[:4].isdigit()]


def _track_record(c: dict) -> dict:
    rows = _annual(c)[-8:]
    fcf = [r.get("free_cash_flow") for r in rows if r.get("free_cash_flow") is not None]
    ni = [r.get("net_income") for r in rows if r.get("net_income") is not None]
    if len(fcf) < 5 and len(ni) < 5:
        return {"score": None, "text": "Fewer than 5 years of history"}
    parts, txt = [], []
    if len(fcf) >= 5:
        k = sum(x > 0 for x in fcf)
        parts.append(k / len(fcf))
        txt.append(f"positive free cash flow in {k} of {len(fcf)} years")
    if len(ni) >= 5:
        k = sum(x > 0 for x in ni)
        parts.append(k / len(ni))
        txt.append(f"a profit in {k} of {len(ni)}")
    return {"score": round(100 * statistics.mean(parts)), "text": "; ".join(txt).capitalize()}


def _share_discipline(c: dict) -> dict:
    rows = [r for r in _annual(c) if r.get("shares_outstanding")]
    if len(rows) < 4:
        return {"score": None, "text": "Not enough share-count history"}
    last = rows[-1]
    first = rows[-6] if len(rows) >= 6 else rows[0]
    years = int(str(last["period"])[:4]) - int(str(first["period"])[:4])
    ratio = last["shares_outstanding"] / first["shares_outstanding"]
    if years <= 0 or not (0.2 < ratio < 5):          # unit changes / splits in XBRL: don't guess
        return {"score": None, "text": "Share count not comparable across years"}
    g = ratio ** (1 / years) - 1
    s = 100.0 if g <= 0 else _band(g, [(0, 100), (0.01, 85), (0.03, 60), (0.06, 30), (0.10, 0)])
    verb = "shrank" if g < 0 else "grew"
    return {"score": round(s), "value": g,
            "text": f"Share count {verb} {abs(g):.1%} a year over {years} years (incl. share-funded deals)"}


def backbone(c: dict, cost: dict | None = None) -> dict:
    comps = {"balance_sheet": _balance_sheet(c), "low_price_margin": _low_price_margin(c, cost),
             "track_record": _track_record(c), "share_discipline": _share_discipline(c)}
    have = {k: x for k, x in comps.items() if x.get("score") is not None}
    w = sum(WEIGHTS[k] for k in have)
    score = round(sum(WEIGHTS[k] * x["score"] for k, x in have.items()) / w) if w >= 0.6 else None
    # "Strong" also needs no glaring hole in the three resilience tests (an average can hide one)
    holes = [LABELS[k] for k in CORE if (comps[k].get("score") is not None and comps[k]["score"] < FLOOR)]
    label = (None if score is None else "Strong" if score >= STRONG and not holes
             else "Adequate" if score >= ADEQUATE else "Weak")
    weakest = min(have.items(), key=lambda kv: kv[1]["score"]) if have else None
    return {"score": score, "label": label, "strong": label == "Strong", "holes": holes,
            "components": {k: {**x, "label": LABELS[k], "weight": WEIGHTS[k]} for k, x in comps.items()},
            "weakest": ({"key": weakest[0], "label": LABELS[weakest[0]], **weakest[1]} if weakest else None)}


# ---------------------------------------------------------------- price check

def _earnings(c: dict, setting: str) -> tuple[float | None, float | None]:
    views = (c.get("valuation") or {}).get("views") or {}
    n, f = views.get("normalised") or {}, views.get("forward") or {}
    if not f.get("ebitda"):
        f = (views.get("current") or {})
    if setting == "strict":
        return n.get("ebitda"), n.get("fcf")
    if setting == "today":
        return f.get("ebitda"), f.get("fcf")
    if n.get("ebitda") is None or f.get("ebitda") is None:
        return None, None
    fcf = None if n.get("fcf") is None or f.get("fcf") is None else (n["fcf"] + f["fcf"]) / 2
    return (n["ebitda"] + f["ebitda"]) / 2, fcf


def price_check(c: dict, treasury: float | None, setting: str = "strict") -> dict:
    mkt = c.get("market") or {}
    ev, mcap, price = mkt.get("ev_usd"), mkt.get("market_cap_usd"), mkt.get("price")
    fx = c.get("fx_to_usd") or 1.0
    ebitda, fcf = _earnings(c, setting)
    if not ev or not mcap or ebitda is None:
        return {"score": None, "text": "Not enough data"}
    e_usd = ebitda * fx
    if e_usd <= 0:
        return {"score": 0, "ev_to_ebitda": None, "fcf_yield": None, "buy_below": None,
                "text": "No EBITDA at these metal prices: not cheap at any price"}
    m = ev / e_usd
    s_ev = _band(m, [(3, 100), (5, 90), (6, 75), (8, 50), (10, 30), (14, 10), (20, 0)])
    fy = None if fcf is None else fcf * fx / mcap
    spread = None if fy is None or treasury is None else fy - treasury
    s_fcf = None if spread is None else _band(spread, [(-0.05, 0), (-0.02, 25), (0, 50), (0.03, 75), (0.06, 100)])
    score = round(0.6 * s_ev + 0.4 * s_fcf) if s_fcf is not None else round(s_ev)
    target_mcap = CHEAP_MULTIPLE * e_usd - (ev - mcap)
    buy_below = price * target_mcap / mcap if price and target_mcap > 0 else None
    txt = f"{m:.1f}x EBITDA"
    if fy is not None:
        txt += f", free-cash-flow yield {fy:.1%}" + (f" vs {treasury:.1%} on a 10-year Treasury" if treasury else "")
    return {"score": score, "ev_to_ebitda": m, "fcf_yield": fy, "spread_vs_treasury": spread,
            "buy_below": buy_below, "upside_to_buy_below": (buy_below / price - 1) if buy_below and price else None,
            "text": txt}


# ---------------------------------------------------------------- verdict

def verdict(bb: dict, pc: dict) -> dict:
    b, s, m, t = bb.get("score"), pc["strict"].get("score"), pc["middle"].get("score"), pc["today"].get("score")
    if b is None or s is None:
        return {"key": "unknown", "label": "Not enough data", "rank": 9,
                "text": "Missing EBITDA or balance-sheet data in the filings (common for royalty/streaming companies)."}
    strong = bb.get("strong")
    if strong and s >= CHEAP:
        return {"key": "reliable_cheap", "label": "Reliable and cheap", "rank": 0,
                "text": "Strong backbone, and cheap even if metal prices fall back to their 10-year average."}
    if strong and m is not None and m >= CHEAP:
        return {"key": "reliable_cheap_if", "label": "Reliable, cheap if metals stay firm", "rank": 1,
                "text": "Strong backbone; cheap only if metal prices stay well above their long-run average."}
    if strong:
        return {"key": "reliable_wait", "label": "Reliable, wait for a better price", "rank": 2,
                "text": ("Cheap only at today's metal prices — the classic peak-of-cycle trap." if t is not None and t >= CHEAP
                         else "Strong backbone but not cheap on any of the three price assumptions.")}
    if b < ADEQUATE and s >= CHEAP:
        return {"key": "cheap_fragile", "label": "Cheap but fragile", "rank": 3,
                "text": "Cheap at long-run prices, but the backbone is weak: cheap for a reason?"}
    if b >= ADEQUATE and s >= CHEAP:
        return {"key": "cheap_adequate", "label": "Cheap, adequate backbone", "rank": 1,
                "text": "Cheap at long-run prices with an adequate (not strong) backbone."}
    return {"key": "pass", "label": "Pass", "rank": 4,
            "text": "Neither a strong backbone nor a cheap price at long-run metal prices."}


def treasury_yield() -> tuple[float | None, str | None]:
    try:
        from src.market import fred_series
        s = fred_series("DGS10")
        return s["close"][-1] / 100, s["dates"][-1]
    except Exception:
        return None, None


def _load() -> list[dict]:
    out = []
    for p in sorted(COMPANIES.glob("*.json")):
        try:
            out.append(json.loads(p.read_text()))
        except Exception:
            continue
    return out


def _costs() -> dict:
    try:
        from src import mine_metrics
        return {r["ticker"]: r for r in mine_metrics.compute_universe()} if hasattr(mine_metrics, "compute_universe") else {}
    except Exception:
        return {}


def evaluate(c: dict, treasury: float | None, cost: dict | None = None) -> dict:
    bb = backbone(c, cost)
    pc = {k: price_check(c, treasury, k) for k in SETTINGS}
    v = c.get("valuation") or {}
    decks = v.get("decks") or {}
    mix = c.get("mix") or {}
    main = max(mix, key=mix.get) if mix else None
    deck = decks.get(main) or {}
    return {"ticker": c["ticker"], "name": c.get("name"), "country": c.get("country"),
            "main_commodity": main, "price": (c.get("market") or {}).get("price"),
            "cycle_premium": deck.get("cycle_premium"),
            "today_ev_to_ebitda": (c.get("ratios") or {}).get("ev_to_ebitda"),
            "backbone": bb, "price_check": pc, "verdict": verdict(bb, pc)}


def all_rows(treasury: float | None = None) -> list[dict]:
    if treasury is None:
        treasury, _ = treasury_yield()
    costs = _costs()
    rows = [evaluate(c, treasury, _cost_for(c["ticker"], costs)) for c in _load()]
    rows.sort(key=lambda r: (r["verdict"]["rank"], -(r["backbone"]["score"] or 0) - (r["price_check"]["strict"]["score"] or 0)))
    return rows


def _cost_for(ticker: str, costs: dict) -> dict | None:
    if ticker in costs:
        return costs[ticker]
    try:
        from src import mine_metrics
        return mine_metrics.for_ticker(ticker)
    except Exception:
        return None


# ---------------------------------------------------------------- market temperature

def _pctile(xs: list[float], x: float) -> float | None:
    xs = [v for v in xs if v is not None]
    if not xs or x is None:
        return None
    return round(100 * sum(v < x for v in xs) / len(xs))


def broad_market() -> dict:
    """US stock market value vs GDP (FRED: non-financial corporate equities / GDP)."""
    try:
        from src.market import fred_series
        eq, gdp = fred_series("NCBEILQ027S"), fred_series("GDP")
        g = dict(zip(gdp["dates"], gdp["close"]))
        ratio = [(d, v / (g[d] * 1000)) for d, v in zip(eq["dates"], eq["close"]) if d in g and g[d]]
        if not ratio:
            raise ValueError("no overlap")
        d, now = ratio[-1]
        hist = [v for _, v in ratio]
        p = _pctile(hist, now)
        return {"value": now, "as_of": d, "percentile": p, "since": ratio[0][0][:4],
                "median": statistics.median(hist),
                "text": (f"US stocks are worth {now:.0%} of GDP — higher than {p}% of quarters since {ratio[0][0][:4]} "
                         f"(median {statistics.median(hist):.0%})."),
                "source": "FRED: NCBEILQ027S ÷ GDP"}
    except Exception as e:
        return {"error": str(e)}


def temperature(rows: list[dict], companies: list[dict] | None = None) -> dict:
    companies = companies if companies is not None else _load()
    today = [r["today_ev_to_ebitda"] for r in rows if r["today_ev_to_ebitda"] and 0 < r["today_ev_to_ebitda"] < 60]
    strict = [r["price_check"]["strict"].get("ev_to_ebitda") for r in rows]
    strict = [x for x in strict if x and 0 < x < 100]
    by_year = {}
    for c in companies:
        for h in (c.get("valuation") or {}).get("own_history") or []:
            x = h.get("ev_to_ebitda")
            if x and 0 < x < 60:
                by_year.setdefault(h["year"], []).append(x)
    hist = {y: statistics.median(v) for y, v in sorted(by_year.items()) if len(v) >= 8}
    med_today = statistics.median(today) if today else None
    cheap_today = sum(1 for r in rows if (r["price_check"]["today"].get("score") or 0) >= CHEAP)
    cheap_strict = sum(1 for r in rows if (r["price_check"]["strict"].get("score") or 0) >= CHEAP)
    metals = {}
    for c in companies:
        for k, d in ((c.get("valuation") or {}).get("decks") or {}).items():
            if k in ("gold", "copper", "silver") and k not in metals and d.get("cycle_premium") is not None:
                metals[k] = {"spot": d["spot"], "long_run": d["long_run"], "premium": d["cycle_premium"]}
    pct = _pctile(list(hist.values()), med_today) if med_today else None
    lines = []
    if metals:
        lines.append("Metal prices are above their 10-year inflation-adjusted averages — "
                     + ", ".join(f"{k} {m['premium']:+.0%}" for k, m in metals.items())
                     + " — so today's mining profits are flattered.")
    if med_today and hist:
        lines.append(f"On today's earnings the median miner trades at {med_today:.1f}x EBITDA, cheaper than "
                     f"{100 - pct}% of year-ends since {min(hist)} (median {statistics.median(hist.values()):.1f}x).")
    if strict:
        lines.append(f"With metals back at their long-run averages, the median miner would be on "
                     f"{statistics.median(strict):.1f}x EBITDA: {cheap_today} of {len(rows)} look cheap at today's "
                     f"prices, only {cheap_strict} at long-run prices.")
    infl = bool(metals) and statistics.mean(m["premium"] for m in metals.values()) > 0.25
    return {"metals": metals, "median_today_ev_ebitda": med_today, "median_strict_ev_ebitda":
            statistics.median(strict) if strict else None, "history": hist, "percentile_vs_history": pct,
            "cheap_today": cheap_today, "cheap_strict": cheap_strict, "n": len(rows),
            "label": ("Metal prices inflated: judge miners at long-run prices" if infl else "Metal prices near normal"),
            "inflated": infl, "lines": lines, "broad_market": broad_market()}


def summary(setting: str = "strict") -> dict:
    treasury, t_date = treasury_yield()
    companies = _load()
    rows = all_rows(treasury)
    return {"rows": rows, "temperature": temperature(rows, companies), "treasury": treasury,
            "treasury_date": t_date, "settings": SETTINGS, "setting": setting,
            "thresholds": {"strong_backbone": STRONG, "adequate_backbone": ADEQUATE, "cheap": CHEAP,
                           "cheap_multiple": CHEAP_MULTIPLE},
            "method": __doc__}


def for_ticker(ticker: str) -> dict | None:
    p = COMPANIES / f"{ticker.upper()}.json"
    if not p.exists():
        return None
    c = json.loads(p.read_text())
    treasury, _ = treasury_yield()
    return evaluate(c, treasury, _cost_for(c["ticker"], {}))


if __name__ == "__main__":
    s = summary()
    t = s["temperature"]
    for ln in t["lines"]:
        print(ln)
    print(t["broad_market"].get("text"), "| 10y Treasury", s["treasury"])
    print(f"{'tic':6}{'backbone':>9} {'strict':>7}{'middle':>7}{'today':>7}  {'EV/EBITDA s':>11} {'buy<':>9} {'price':>8}  verdict / weakest")
    for r in s["rows"]:
        pc = r["price_check"]
        bb = r["backbone"]
        ev = pc["strict"].get("ev_to_ebitda")
        bbw = (bb.get("weakest") or {}).get("label", "")
        bl = pc["strict"].get("buy_below")
        print(f"{r['ticker']:6}{str(bb['score']):>9} {str(pc['strict'].get('score')):>7}{str(pc['middle'].get('score')):>7}"
              f"{str(pc['today'].get('score')):>7}  {'' if ev is None else f'{ev:11.1f}'} "
              f"{'' if bl is None else f'{bl:9.2f}'} {r['price'] or 0:8.2f}  {r['verdict']['label']} / {bbw}")
