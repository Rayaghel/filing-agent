"""Market data: share prices, FX, commodity spot history and futures curves.

Sources: Yahoo Finance chart API (prices, futures) and FRED (IMF monthly
commodity prices). Both are free and need no key.
"""
from datetime import date, datetime, timezone

from src import http
from src.universe import COMMODITIES

YAHOO = "https://query1.finance.yahoo.com/v8/finance/chart/{sym}?range={rng}&interval={iv}"
FRED = "https://fred.stlouisfed.org/graph/fredgraph.csv?id={sid}"
MONTH_CODES = "FGHJKMNQUVXZ"


def yahoo_series(symbol: str, rng: str = "10y", interval: str = "1mo", max_age_hours: float = 6) -> dict:
    """{'dates': [...], 'close': [...], 'currency': str, 'price': float}"""
    data = http.get(YAHOO.format(sym=symbol, rng=rng, iv=interval), max_age_hours=max_age_hours)
    res = (data.get("chart") or {}).get("result")
    if not res:
        return {"dates": [], "close": [], "currency": None, "price": None}
    r = res[0]
    ts = r.get("timestamp") or []
    closes = (r.get("indicators", {}).get("quote") or [{}])[0].get("close") or []
    dates, vals = [], []
    for t, c in zip(ts, closes):
        if c is None:
            continue
        dates.append(datetime.fromtimestamp(t, tz=timezone.utc).date().isoformat())
        vals.append(round(float(c), 4))
    meta = r.get("meta", {})
    return {"dates": dates, "close": vals, "currency": meta.get("currency"),
            "price": meta.get("regularMarketPrice")}


def fred_series(series_id: str) -> dict:
    text = http.get(FRED.format(sid=series_id), as_json=False, max_age_hours=24)
    dates, vals = [], []
    for line in text.strip().splitlines()[1:]:
        d, v = line.split(",")
        if v and v != ".":
            dates.append(d)
            vals.append(float(v))
    return {"dates": dates, "close": vals}


def fx_to_usd(currency: str) -> float:
    """How many USD one unit of `currency` buys (latest)."""
    if not currency or currency == "USD":
        return 1.0
    s = yahoo_series(f"{currency}USD=X", rng="5d", interval="1d")
    return float(s["price"] or s["close"][-1])


def stock_quote(ticker: str) -> dict:
    """Latest price plus 10y monthly and 1y daily history."""
    monthly = yahoo_series(ticker, "10y", "1mo")
    daily = yahoo_series(ticker, "1y", "1d", max_age_hours=2)
    closes = daily["close"]
    price = daily["price"] or (closes[-1] if closes else None)
    hi52 = max(closes) if closes else None
    lo52 = min(closes) if closes else None
    hist_hi = max(monthly["close"]) if monthly["close"] else None
    return {
        "price": price,
        "currency": daily["currency"],
        "high_52w": hi52,
        "low_52w": lo52,
        "drawdown_52w": (price / hi52 - 1) if price and hi52 else None,
        "drawdown_10y": (price / hist_hi - 1) if price and hist_hi else None,
        "monthly": monthly,
        "daily": {"dates": daily["dates"], "close": daily["close"]},
    }


YAHOO_PERIOD = "https://query1.finance.yahoo.com/v8/finance/chart/{sym}?period1={a}&period2={b}&interval=1d"


def monthly_from_daily(symbol: str, start_year: int = 2000) -> dict:
    """Month-end closes built from daily data.

    Yahoo's own monthly bars (and range=max) skip roughly one month in seven for
    futures, so we fetch daily prices in 5-year windows and take each month's last close.
    """
    import calendar
    by_month: dict[str, tuple[str, float]] = {}
    year = start_year
    this_year = datetime.now(timezone.utc).year
    while year <= this_year:
        a = calendar.timegm((year, 1, 1, 0, 0, 0))
        b = calendar.timegm((min(year + 5, this_year + 1), 1, 1, 0, 0, 0))
        recent = year + 5 > this_year
        data = http.get(YAHOO_PERIOD.format(sym=symbol, a=a, b=b), max_age_hours=6 if recent else 24 * 30)
        res = (data.get("chart") or {}).get("result") or []
        if res:
            r = res[0]
            closes = (r.get("indicators", {}).get("quote") or [{}])[0].get("close") or []
            for t, c in zip(r.get("timestamp") or [], closes):
                if c is None:
                    continue
                d = datetime.fromtimestamp(t, tz=timezone.utc).date().isoformat()
                prev = by_month.get(d[:7])
                if prev is None or d >= prev[0]:
                    by_month[d[:7]] = (d, round(float(c), 4))
        year += 5
    months = sorted(by_month)
    return {"dates": [f"{m}-01" for m in months], "close": [by_month[m][1] for m in months]}


def commodity_history(key: str) -> dict:
    """Monthly price history for a commodity, in its native unit."""
    c = COMMODITIES[key]
    if "yahoo" in c:
        s = monthly_from_daily(c["yahoo"])
        spot = yahoo_series(c["yahoo"], "5d", "1d", max_age_hours=1)
        s["price"] = spot["price"] or (s["close"][-1] if s["close"] else None)
        s["source"] = f"Yahoo Finance {c['yahoo']} (front-month futures)"
    else:
        s = fred_series(c["fred"])
        s["price"] = s["close"][-1] if s["close"] else None
        s["source"] = f"FRED {c['fred']} (IMF monthly average)"
    s["unit"] = c["unit"]
    s["label"] = c["label"]
    return s


def futures_curve(key: str, months_ahead: int = 24) -> list[dict]:
    """Settlement prices of individual futures contracts = market-implied path."""
    c = COMMODITIES[key]
    if "curve_root" not in c:
        return []
    today = date.today()
    out = []
    for i in range(1, months_ahead + 1):
        y = today.year + (today.month - 1 + i) // 12
        m = (today.month - 1 + i) % 12 + 1
        sym = f"{c['curve_root']}{MONTH_CODES[m - 1]}{str(y)[-2:]}.{c['curve_exch']}"
        try:
            s = yahoo_series(sym, "5d", "1d", max_age_hours=12)
        except Exception:
            continue
        p = s["price"] or (s["close"][-1] if s["close"] else None)
        if p:
            out.append({"month": f"{y}-{m:02d}", "price": p, "symbol": sym})
    return out


def monthly_total_return_series(symbol: str, rng: str = "10y") -> dict:
    """Monthly close plus dividend-adjusted close (for total-return backtests)."""
    data = http.get(YAHOO.format(sym=symbol, rng=rng, iv="1mo") + "&events=div", max_age_hours=12)
    r = data["chart"]["result"][0]
    ts = r.get("timestamp") or []
    close = r["indicators"]["quote"][0]["close"]
    adj = (r["indicators"].get("adjclose") or [{}])[0].get("adjclose") or close
    out = {"dates": [], "close": [], "adj": []}
    for t, c, a in zip(ts, close, adj):
        if c is None or a is None:
            continue
        out["dates"].append(datetime.fromtimestamp(t, tz=timezone.utc).date().isoformat()[:7])
        out["close"].append(float(c))
        out["adj"].append(float(a))
    return out
