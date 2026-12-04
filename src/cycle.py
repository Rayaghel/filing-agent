"""Market-cycle indicators for copper and gold: measuring the state of the physical
and investment market instead of forecasting the price.

Each indicator carries: its current reading, its history (monthly, for a sparkline),
the percentile of the reading vs its own history, a plain-English reading, the source
and date, and a quick test of whether the reading lined up with the NEXT 3 / 6 months'
price change (Spearman rank correlation; p-value from an effective sample size that
divides n by the horizon because overlapping windows are not independent).

Sources (all free, no key):
  copper  futures curve (Yahoo, contract months HG..CMX), LME + Shanghai warehouse
          stocks (src/supply.py), smelter heat index (src/smelters.py), China imports
          (FRED, as in src/drivers.py), CFTC Commitments of Traders (Socrata API),
          treatment-charge headlines (Google News RSS).
  gold    US 10y real yield (FRED DFII10) and its rolling correlation with gold, gold
          futures carry -> implied lease rate (Yahoo + FRED DGS1), GLD tonnes (SPDR CSV)
          with a GLD dollar-volume fallback (Yahoo), CFTC positioning.

Sources that are blocked, paywalled or need a login are listed as unavailable with
the reason; nothing is invented. Results are cached in data/processed/cycle/.

Run:  python -m src.cycle            (rebuild both)
"""
import json
import math
import re
import time
from datetime import date, datetime, timezone

import numpy as np
import pandas as pd
import requests

from src import http
from src.config import PROCESSED_DIR

DIR = PROCESSED_DIR / "cycle"
MAX_AGE_HOURS = 20
SPARK_MONTHS = 120
UA = {"User-Agent": "Mozilla/5.0 (compatible; filing-agent/0.1)"}

CFTC = ("https://publicreporting.cftc.gov/resource/6dca-aqww.json?$select=report_date_as_yyyy_mm_dd,"
        "open_interest_all,noncomm_positions_long_all,noncomm_positions_short_all"
        "&$where=cftc_contract_market_code='{code}'&$order=report_date_as_yyyy_mm_dd&$limit=5000")
CFTC_CODES = {"gold": ("088691", "GOLD - COMMODITY EXCHANGE INC."),
              "copper": ("085692", "COPPER- #1 - COMMODITY EXCHANGE INC.")}
GLD_CSV = "https://www.spdrgoldshares.com/assets/dynamic/GLD/GLD_US_archive_EN.csv"
NEWS = "https://news.google.com/rss/search?q={q}&hl=en-US&gl=US&ceid=US:en"


# ---------------------------------------------------------------- helpers

def _blocked_reason(e: Exception) -> str:
    s = str(e)
    if "403" in s and ("Tunnel" in s or "tunnel" in s or "ProxyError" in type(e).__name__ or "Proxy" in s):
        return "host blocked by this server's network proxy"
    if isinstance(e, requests.HTTPError) and e.response is not None:
        return f"HTTP {e.response.status_code}"
    return type(e).__name__ + ": " + s[:120]


def _fetch(url: str, name: str, max_age_hours: float = 20, as_json: bool = False):
    """One-shot GET with a file cache under data/processed/cycle/raw (no retries: a blocked
    host should fail fast). Falls back to a stale cached copy if the live fetch fails."""
    raw = DIR / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    path = raw / name
    if path.exists() and time.time() - path.stat().st_mtime < max_age_hours * 3600:
        text = path.read_text()
        return json.loads(text) if as_json else text
    try:
        r = requests.get(url, headers=UA, timeout=30)
        r.raise_for_status()
        path.write_text(r.text)
        return r.json() if as_json else r.text
    except Exception:
        if path.exists():                    # stale but real
            text = path.read_text()
            return json.loads(text) if as_json else text
        raise


def _monthly(dates, values) -> pd.Series:
    """Last observation of each calendar month, indexed by monthly Period."""
    s = pd.Series([float(v) for v in values], index=pd.PeriodIndex([d[:7] for d in dates], freq="M"))
    s = s[~s.index.duplicated(keep="last")].sort_index()
    return s.asfreq("M") if len(s) else s


def _pctile(hist, x) -> float | None:
    h = np.asarray([v for v in hist if v is not None and not (isinstance(v, float) and math.isnan(v))], dtype=float)
    if len(h) < 12 or x is None:
        return None
    return round(float((h < x).mean() * 100 + (h == x).mean() * 50), 0)


def _spark(s: pd.Series, n: int = SPARK_MONTHS, nd: int = 3) -> dict:
    s = s.dropna().iloc[-n:]
    return {"dates": [str(p) for p in s.index], "values": [round(float(v), nd) for v in s.values]}


_PRICES: dict = {}


def _logp(key: str) -> pd.Series:
    if key not in _PRICES:
        from src.market import commodity_history
        h = commodity_history(key)
        _PRICES[key] = np.log(_monthly(h["dates"], h["close"]))
    return _PRICES[key]


def predictive_test(x: pd.Series, key: str, lag: int = 0, horizons=(3, 6)) -> dict:
    """Spearman rank correlation of the indicator (as it was knowable at month-end, i.e.
    shifted by its publication lag) with the next h months' log price change.
    Overlapping h-month windows -> effective n = n / h for the p-value."""
    from scipy.stats import spearmanr, t as tdist
    p = _logp(key)
    x = x.dropna()
    if len(x) < 24:
        return {}
    idx = pd.period_range(min(x.index.min(), p.index.min()), max(x.index.max(), p.index.max()), freq="M")
    x = x.reindex(idx).shift(lag)
    p = p.reindex(idx)
    out = {}
    for h in horizons:
        y = p.shift(-h) - p
        m = pd.concat([x, y], axis=1).dropna()
        if len(m) < 24:
            continue
        r = float(spearmanr(m.iloc[:, 0], m.iloc[:, 1])[0])
        n = max(len(m) // h, 4)
        tt = r * math.sqrt((n - 2) / max(1 - r * r, 1e-9))
        out[f"next_{h}m"] = {"rho": round(r, 2), "p": round(float(2 * tdist.sf(abs(tt), n - 2)), 2),
                             "n": len(m), "eff_n": n, "from": str(m.index[0]), "to": str(m.index[-1])}
    return out


def _ind(id_, name, *, reading=None, fmt=None, unit="", as_of=None, percentile=None, history_from=None,
         meaning="", source="", spark=None, test=None, status="ok", note=None) -> dict:
    return {"id": id_, "name": name, "reading": reading, "reading_fmt": fmt, "unit": unit, "as_of": as_of,
            "percentile": percentile, "history_from": history_from, "meaning": meaning, "source": source,
            "spark": spark, "test": test or {}, "status": status, "note": note}


def _unavailable(id_, name, reason, source="") -> dict:
    return _ind(id_, name, status="unavailable", meaning=reason, source=source)


def _safe(fn, id_, name, source=""):
    try:
        return fn()
    except Exception as e:
        return _unavailable(id_, name, f"Could not load: {_blocked_reason(e)}.", source)


def _tilt(pct, hi_text, lo_text, mid_text="Around its usual level."):
    if pct is None:
        return mid_text
    return hi_text if pct >= 80 else lo_text if pct <= 20 else mid_text


# ---------------------------------------------------------------- futures curve snapshots

ACTIVE_MONTHS = {"gold": {2, 4, 6, 8, 10, 12}}   # gold's liquid contract months; others on Yahoo are often stale


def _curve_snapshot(key: str) -> dict | None:
    """Annualised slope of the futures curve over the next ~13 months: a log-linear fit through
    the quoted contracts, which is less sensitive to one stale quote than a two-point spread."""
    from src.forecast import _clean_curve
    from src.market import futures_curve
    curve = _clean_curve(futures_curve(key, months_ahead=14))
    act = ACTIVE_MONTHS.get(key)
    if act:
        curve = [c for c in curve if int(c["month"][5:7]) in act]
    if len(curve) < 4:
        return None
    m0 = int(curve[0]["month"][:4]) * 12 + int(curve[0]["month"][5:7])
    x = np.array([int(c["month"][:4]) * 12 + int(c["month"][5:7]) - m0 for c in curve], dtype=float)
    y = np.log([c["price"] for c in curve])
    slope = float(np.polyfit(x, y, 1)[0])
    snap = {"front": curve[0], "back": curve[-1], "n": len(curve), "span_months": int(x[-1]),
            "slope_pct_yr": round((math.exp(slope * 12) - 1) * 100, 2)}
    hist_path = DIR / "curve_history.json"
    hist = json.loads(hist_path.read_text()) if hist_path.exists() else {}
    hist.setdefault(key, {})[date.today().isoformat()] = {"slope_pct_yr": snap["slope_pct_yr"],
                                                         "front": curve[0]["price"]}
    DIR.mkdir(parents=True, exist_ok=True)
    hist_path.write_text(json.dumps(hist))
    snap["history"] = hist[key]
    return snap


# ---------------------------------------------------------------- copper

def copper_curve() -> dict:
    name = "Futures curve slope (next ~12 months)"
    s = _curve_snapshot("copper")
    if not s:
        return _unavailable("curve", name, "Not enough futures contracts quoted on Yahoo today.", "Yahoo Finance")
    sp = s["slope_pct_yr"]
    h = s["history"]
    vals = [v["slope_pct_yr"] for v in h.values() if v.get("slope_pct_yr") is not None]
    pct = _pctile(vals, sp) if len(vals) >= 60 else None
    shape = "backwardation (nearby dearer than later: physical tightness)" if sp < -0.5 else \
        "contango (later dearer than nearby: normal carry, no sign of a shortage)" if sp > 0.5 else "a flat shape"
    return _ind("curve", name, reading=sp, fmt=f"{sp:+.1f}% a year ({s['front']['symbol']} → {s['back']['symbol']})",
                unit="%/yr", as_of=date.today().isoformat(), percentile=pct, history_from=min(h),
                meaning=f"The curve is in {shape}. Full carry (interest + storage) is roughly +4–6% a year, "
                        f"so a slope well below that also hints at tightness.",
                source=f"Yahoo Finance COMEX contract months (log-linear fit through {s['n']} contracts)",
                spark={"dates": sorted(h), "values": [h[d].get("slope_pct_yr") for d in sorted(h)]},
                note=None if pct is not None else
                f"Yahoo drops expired contracts, so there is no free curve history: we save a snapshot each day "
                f"(since {min(h)}). A percentile appears after ~60 snapshots.")


def _supply_summary() -> dict:
    p = PROCESSED_DIR / "supply" / "copper_summary.json"
    return json.loads(p.read_text()) if p.exists() else {}


def copper_lme() -> dict:
    name = "LME warehouse stocks"
    S = _supply_summary()
    lme = S.get("lme") or {}
    if not lme.get("dates"):
        return _unavailable("lme", name, "Supply data not built yet (python -m src.supply).", "LME via westmetall.com")
    s = _monthly(lme["dates"], lme["values"])
    cur = lme["values"][-1]
    pct = _pctile(lme["values"], cur)
    yr = lme["values"][max(0, len(lme["values"]) - 253)]
    return _ind("lme", name, reading=cur, fmt=f"{cur / 1000:,.0f} kt ({(cur / yr - 1) * 100:+.0f}% y/y)", unit="t",
                as_of=lme["dates"][-1], percentile=pct, history_from=lme["dates"][0],
                meaning=_tilt(pct, "High stocks: plenty of metal on hand, a loose market.",
                              "Low stocks: little spare metal in LME sheds, a tight market."),
                source="LME daily stocks via westmetall.com", spark=_spark(s / 1000, nd=1),
                test=predictive_test(s, "copper"))


def copper_shfe() -> dict:
    name = "Shanghai (SHFE) warehouse stocks"
    sh = _supply_summary().get("shfe") or {}
    if not sh.get("dates"):
        return _unavailable("shfe", name, "No SHFE data cached.", "SHFE weekly stocks report")
    s = _monthly(sh["dates"], sh["values"])
    cur = sh["values"][-1]
    pct = _pctile(sh["values"], cur)
    stale = (date.today() - date.fromisoformat(sh["dates"][-1])).days > 30
    return _ind("shfe", name, reading=cur, fmt=f"{cur / 1000:,.0f} kt", unit="t", as_of=sh["dates"][-1],
                percentile=pct, history_from=sh["dates"][0], status="stale" if stale else "ok",
                meaning=_tilt(pct, "High Chinese exchange stocks: a loose market in China.",
                              "Low Chinese exchange stocks: tight in China.") +
                (" Strongly seasonal (stocks build after Chinese New Year)." if not stale else ""),
                source="SHFE weekly stocks report", spark=_spark(s / 1000, nd=1),
                test=predictive_test(s, "copper"),
                note="SHFE moved its weekly files in late 2025 (old URLs now return 404), so this series stops there."
                if stale else None)


def copper_smelters() -> dict:
    name = "Smelter activity (satellite heat)"
    p = PROCESSED_DIR / "smelters" / "summary.json"
    if not p.exists():
        return _unavailable("smelters", name, "Smelter index not built yet (python -m src.smelters).", "Sentinel-2")
    ix = json.loads(p.read_text())
    vals = ix["world"]
    s = pd.Series(vals, index=pd.PeriodIndex(ix["months"], freq="M"), dtype=float)
    s3 = s.rolling(3, min_periods=2).mean()
    cur = float(s3.dropna().iloc[-1])
    pct = _pctile(s3.dropna().values, cur)
    return _ind("smelters", name, reading=round(cur, 1), fmt=f"{cur:.0f}% of normal (3-month avg)", unit="%",
                as_of=str(s3.dropna().index[-1]), percentile=pct, history_from=ix["months"][0],
                meaning=_tilt(pct, "Smelters running hot: more refined copper being made (supply side).",
                              "Smelters running cool: less refined output (cuts, outages or low TCs).") +
                " Supply side: lower activity would, on its own, support the price.",
                source="Sentinel-2 hot-pixel index of 23 smelters (this app)", spark=_spark(s3, nd=1),
                test=predictive_test(s3, "copper"),
                note="A heat proxy, not tonnes; cloudy months are noisy.")


def china_imports() -> dict:
    name = "China imports (demand proxy)"
    from src.market import fred_series
    f = fred_series("XTIMVA01CNM667S")
    s = _monthly(f["dates"], f["close"])
    yoy = (s.rolling(3).mean() / s.rolling(3).mean().shift(12) - 1) * 100
    yoy = yoy.dropna()
    cur = float(yoy.iloc[-1])
    pct = _pctile(yoy.values, cur)
    return _ind("china", name, reading=round(cur, 1), fmt=f"{cur:+.1f}% y/y (3-month avg)", unit="%",
                as_of=str(yoy.index[-1]), percentile=pct, history_from=str(yoy.index[0]),
                meaning=_tilt(pct, "Chinese imports growing fast: strong demand pull.",
                              "Chinese imports shrinking: weak demand pull.") +
                " All goods, in dollars, so it also moves with prices — a rough proxy for metal demand.",
                source="FRED XTIMVA01CNM667S (OECD), ~2-month publication lag", spark=_spark(yoy, nd=1),
                test=predictive_test(yoy, "copper", lag=2))


def tc_headlines() -> dict:
    name = "Treatment charges (TC/RCs)"
    try:
        q = "copper treatment charges TC"
        text = http.get(NEWS.format(q=requests.utils.quote(q)), as_json=False, max_age_hours=12)
    except Exception as e:
        return _unavailable("tc", name, f"No free TC/RC price series exists (benchmarks are set privately and "
                                        f"reported by paid services); headline search failed: {_blocked_reason(e)}.")
    items = []
    for it in re.findall(r"<item>(.*?)</item>", text, re.S):
        t = re.search(r"<title>(.*?)</title>", it, re.S)
        d = re.search(r"<pubDate>(.*?)</pubDate>", it)
        lk = re.search(r"<link>(.*?)</link>", it)
        if not t:
            continue
        title = re.sub(r"<!\[CDATA\[|\]\]>", "", t.group(1)).replace("&amp;", "&").replace("&#39;", "'").replace("&quot;", '"')
        if not re.search(r"treatment|TC/RC|\bTCs?\b|processing fee", title, re.I):
            continue
        try:
            dt = datetime.strptime(d.group(1)[:16], "%a, %d %b %Y").date().isoformat() if d else None
        except ValueError:
            dt = None
        items.append({"title": title.strip(), "date": dt, "url": lk.group(1) if lk else None})
    items.sort(key=lambda x: x["date"] or "", reverse=True)
    items = items[:4]
    if not items:
        return _unavailable("tc", name, "No free TC/RC price series exists, and no recent headlines mention them.")
    return _ind("tc", name, fmt="headlines only", as_of=items[0]["date"], status="headlines",
                meaning="Very low (even negative) TCs mean smelters are fighting for scarce concentrate: a sign of "
                        "a tight mine-supply market. There is no free series, so we only show recent headlines.",
                source="Google News RSS", note=json.dumps(items))


# ---------------------------------------------------------------- CFTC (both metals)

def cftc(key: str) -> dict:
    name = "Speculative positioning (CFTC, non-commercial net long)"
    code, mkt = CFTC_CODES[key]
    try:
        rows = _fetch(CFTC.format(code=code), f"cftc_{key}.json", as_json=True)
    except Exception as e:
        return _unavailable("cftc", name, f"CFTC public API unreachable here ({_blocked_reason(e)}). "
                                          "It is free; it will load on a server that can reach publicreporting.cftc.gov.",
                            "CFTC Commitments of Traders (legacy, futures only)")
    dates, vals = [], []
    for r in rows:
        try:
            oi = float(r["open_interest_all"])
            net = float(r["noncomm_positions_long_all"]) - float(r["noncomm_positions_short_all"])
            dates.append(r["report_date_as_yyyy_mm_dd"][:10])
            vals.append(net / oi * 100 if oi else None)
        except (KeyError, TypeError, ValueError):
            continue
    if len(vals) < 52:
        return _unavailable("cftc", name, "CFTC returned too little data.", "CFTC")
    cutoff = str(int(dates[-1][:4]) - 10) + dates[-1][4:]
    hist10 = [v for d, v in zip(dates, vals) if d >= cutoff]
    cur = vals[-1]
    pct = _pctile(hist10, cur)
    s = _monthly(dates, vals)
    return _ind("cftc", name, reading=round(cur, 1), fmt=f"{cur:+.1f}% of open interest", unit="%",
                as_of=dates[-1], percentile=pct, history_from=cutoff,
                meaning=_tilt(pct, "Speculators are heavily long: a crowded trade, vulnerable if they sell.",
                              "Speculators are light or short: little speculative length left to sell.") +
                " Percentile vs the last 10 years.",
                source=f"CFTC COT legacy futures-only, {mkt} (weekly, Tuesday data, published Friday)",
                spark=_spark(s, nd=1), test=predictive_test(s, key))


# ---------------------------------------------------------------- gold

def _dfii10() -> pd.Series:
    from src.market import fred_series
    f = fred_series("DFII10")
    return _monthly(f["dates"], f["close"])


def real_yield() -> dict:
    name = "US 10-year real yield"
    from src.market import fred_series
    f = fred_series("DFII10")
    s = _monthly(f["dates"], f["close"])
    cur = f["close"][-1]
    pct = _pctile(s.values, cur)
    return _ind("real_yield", name, reading=cur, fmt=f"{cur:.2f}%", unit="%", as_of=f["dates"][-1],
                percentile=pct, history_from=f["dates"][0],
                meaning=_tilt(pct, "High real yields: holding gold (no interest) is expensive — historically a headwind.",
                              "Low real yields: little cost to hold gold — historically a tailwind.") +
                " See the next row: this link has been weak since 2022.",
                source="FRED DFII10 (10y TIPS yield)", spark=_spark(s, nd=2), test=predictive_test(s, "gold"))


def real_yield_corr() -> dict:
    name = "Gold vs real yield: rolling 36-month correlation"
    ry = _dfii10()
    p = _logp("gold")
    idx = pd.period_range(max(ry.index.min(), p.index.min()), min(ry.index.max(), p.index.max()), freq="M")
    d = pd.DataFrame({"g": p.reindex(idx).diff(), "r": ry.reindex(idx).diff()})
    c = d["g"].rolling(36, min_periods=30).corr(d["r"]).dropna()
    cur = float(c.iloc[-1])
    pct = _pctile(c.values, cur)
    pre = c[c.index < pd.Period("2022-01", "M")]
    mean_pre = float(pre.mean()) if len(pre) else None
    broke = cur > -0.2 and mean_pre is not None and mean_pre < -0.3
    return _ind("ry_corr", name, reading=round(cur, 2), fmt=f"{cur:+.2f}", unit="", as_of=str(c.index[-1]),
                percentile=pct, history_from=str(c.index[0]),
                meaning=(f"Before 2022 gold and real yields moved opposite (average {mean_pre:+.2f}). "
                         if mean_pre is not None else "") +
                ("Now the link is weak: gold rose despite high real yields (central-bank buying is the usual explanation)."
                 if broke else "The usual inverse link still holds." if cur <= -0.3 else "The link is weaker than it used to be."),
                source="FRED DFII10 + Yahoo GC=F, monthly changes", spark=_spark(c, nd=2),
                note="Describes the relationship; not itself a buy/sell signal.")


def gold_lease() -> dict:
    name = "Gold futures carry → implied lease rate"
    s = _curve_snapshot("gold")
    from src.market import fred_series
    if not s:
        return _unavailable("lease", name, "Not enough gold contracts quoted on Yahoo today.", "Yahoo Finance")
    f = fred_series("DGS1")
    r1 = f["close"][-1]
    carry = s["slope_pct_yr"]
    lease = r1 - carry
    h = s["history"]
    leases = [r1 - v["slope_pct_yr"] for v in h.values() if v.get("slope_pct_yr") is not None]
    pct = _pctile(leases, lease) if len(leases) >= 60 else None
    return _ind("lease", name, reading=round(lease, 2), fmt=f"{lease:+.2f}% (1y yield {r1:.2f}% − carry {carry:.2f}%)",
                unit="%", as_of=date.today().isoformat(), percentile=pct, history_from=min(h),
                meaning=("Positive: futures carry is below interest rates, so borrowing physical gold costs "
                         "something — a sign of tight physical metal." if lease > 0.75 else
                         "Near zero or negative: futures carry ≈ interest rates, no sign of a physical squeeze."),
                source=f"Yahoo COMEX active months ({s['n']} contracts) + FRED DGS1. Rough: Yahoo quotes can be "
                       "stale and it ignores storage and the T-bill/SOFR gap — treat ±1 pt as noise",
                spark={"dates": sorted(h), "values": [round(r1 - h[d]["slope_pct_yr"], 2)
                                                       for d in sorted(h) if h[d].get("slope_pct_yr") is not None]},
                note=None if pct is not None else f"No free history; daily snapshots saved since {min(h)}.")


def _parse_gld(text: str) -> tuple[list, list]:
    lines = text.splitlines()
    hi = next((i for i, l in enumerate(lines) if "Tonnes" in l), None)
    if hi is None:
        return [], []
    head = [h.strip() for h in lines[hi].split(",")]
    col = next(i for i, h in enumerate(head) if "Tonnes" in h)
    out = {}
    for l in lines[hi + 1:]:
        cells = [c.strip().strip('"') for c in l.split(",")]
        if len(cells) <= col:
            continue
        try:
            d = datetime.strptime(cells[0], "%d-%b-%Y").date().isoformat()
            out[d] = float(cells[col])
        except ValueError:
            continue
    ds = sorted(out)
    return ds, [out[d] for d in ds]


def gld_holdings() -> dict:
    name = "Gold ETF holdings (GLD tonnes)"
    try:
        dates, vals = _parse_gld(_fetch(GLD_CSV, "gld_archive.csv"))
        if len(vals) < 250:
            raise ValueError("archive had too few rows")
    except Exception as e:
        return gld_volume_fallback(f"SPDR archive unreachable here ({_blocked_reason(e)})")
    s = _monthly(dates, vals)
    cur = vals[-1]
    yr = vals[max(0, len(vals) - 253)]
    chg = (s.diff(3) / s.shift(3) * 100).dropna()
    pct = _pctile(chg.values, float(chg.iloc[-1]))
    return _ind("gld", name, reading=cur, fmt=f"{cur:,.0f} t ({(cur / yr - 1) * 100:+.0f}% y/y)", unit="t",
                as_of=dates[-1], percentile=pct, history_from=dates[0],
                meaning=_tilt(pct, "Western investors are adding to ETF gold quickly.",
                              "Western investors are pulling gold out of ETFs.") +
                " Percentile is of the 3-month change in tonnes.",
                source="SPDR Gold Shares daily archive", spark=_spark(s, nd=0), test=predictive_test(chg, "gold"))


def gld_volume_fallback(reason: str) -> dict:
    name = "Gold ETF activity (GLD dollar volume — fallback)"
    from src.market import YAHOO
    data = http.get(YAHOO.format(sym="GLD", rng="max", iv="1mo"), max_age_hours=24)
    r = data["chart"]["result"][0]
    q = r["indicators"]["quote"][0]
    dates, vals = [], []
    for t, c, v in zip(r["timestamp"], q["close"], q["volume"]):
        if c is None or v is None:
            continue
        dates.append(datetime.fromtimestamp(t, tz=timezone.utc).date().isoformat())
        vals.append(c * v / 1e9)
    s = _monthly(dates, vals).rolling(3, min_periods=2).mean().dropna()
    cur = float(s.iloc[-1])
    hist = s[s.index >= s.index[-1] - 120]
    pct = _pctile(hist.values, cur)
    return _ind("gld", name, reading=round(cur, 1), fmt=f"${cur:,.0f}bn traded / month (3-month avg)", unit="USD bn",
                as_of=str(s.index[-1]), percentile=pct, history_from=str(hist.index[0]),
                meaning=_tilt(pct, "Unusually heavy trading in GLD: high investor attention (buying OR selling).",
                              "Quiet trading in GLD: low investor attention.") +
                " Volume is not holdings — it can't tell inflows from outflows.",
                source="Yahoo Finance GLD monthly volume × price", spark=_spark(s, nd=1),
                test=predictive_test(s, "gold"),
                note=f"Holdings in tonnes would be better, but the {reason}.")


# ---------------------------------------------------------------- build

UNAVAILABLE = {
    "copper": [
        {"name": "COMEX copper warehouse stocks",
         "why": "CME's daily stocks file blocks automated downloads (its terms prohibit scraping) — not used."},
        {"name": "LME stocks by warrant status / cancelled warrants",
         "why": "LME data beyond the headline total is paywalled — not scraped."},
    ],
    "gold": [
        {"name": "Central-bank gold buying",
         "why": "World Gold Council data needs a login; the IMF data API (api.imf.org / dataservices.imf.org) "
                "is blocked by this server's network proxy, so not loaded."},
    ],
}

FOOTER = ("These indicators describe the current state of the market. None of them has been shown here to predict "
          "the price: the last column tests each one against the following 3 and 6 months' price change "
          "(Spearman rank correlation; p-values use an effective sample of n ÷ horizon because overlapping windows "
          "are not independent). With this many tests, one p below 0.10 is expected by chance alone.")


def build(key: str) -> dict:
    if key == "copper":
        inds = [_safe(copper_curve, "curve", "Futures curve: 12-month spread", "Yahoo"),
                _safe(copper_lme, "lme", "LME warehouse stocks"),
                _safe(copper_shfe, "shfe", "Shanghai (SHFE) warehouse stocks"),
                _safe(copper_smelters, "smelters", "Smelter activity (satellite heat)"),
                _safe(china_imports, "china", "China imports (demand proxy)", "FRED"),
                _safe(lambda: cftc("copper"), "cftc", "Speculative positioning (CFTC)", "CFTC"),
                _safe(tc_headlines, "tc", "Treatment charges (TC/RCs)")]
    elif key == "gold":
        inds = [_safe(real_yield, "real_yield", "US 10-year real yield", "FRED"),
                _safe(real_yield_corr, "ry_corr", "Gold vs real yield correlation"),
                _safe(gold_lease, "lease", "Gold implied lease rate", "Yahoo"),
                _safe(gld_holdings, "gld", "Gold ETF holdings"),
                _safe(lambda: cftc("gold"), "cftc", "Speculative positioning (CFTC)", "CFTC")]
    else:
        raise KeyError(key)
    out = {"commodity": key, "updated": datetime.now(timezone.utc).isoformat(timespec="minutes"),
           "indicators": inds, "unavailable": UNAVAILABLE.get(key, []), "footer": FOOTER}
    DIR.mkdir(parents=True, exist_ok=True)
    (DIR / f"{key}.json").write_text(json.dumps(out))
    return out


def get(key: str, max_age_hours: float = MAX_AGE_HOURS) -> dict:
    """Cached result; rebuilt only when missing (the daily refresh keeps it fresh)."""
    p = DIR / f"{key}.json"
    if p.exists():
        d = json.loads(p.read_text())
        d["stale"] = time.time() - p.stat().st_mtime > max_age_hours * 3600 * 2
        return d
    return build(key)


if __name__ == "__main__":
    for k in ("copper", "gold"):
        d = build(k)
        print(f"== {k}")
        for i in d["indicators"]:
            t6 = i["test"].get("next_6m") or {}
            print(f"  {i['name'][:48]:48s} {i['status']:11s} {str(i['reading_fmt'])[:42]:42s} "
                  f"pct={i['percentile']}  6m rho={t6.get('rho')} p={t6.get('p')}")
