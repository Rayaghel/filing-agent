"""Backtest of "AI pick": replay past dates with the news available then.

For each quarter-end since 2019, for copper and gold:
  1. fetch the headlines published in the 30 days before that date (Google News
     date operators; later articles are dropped),
  2. rebuild the driver analysis with data up to that month only,
  3. let the LLM set the scenario exactly as the live "AI pick" does,
  4. compare its 12-month price with what actually happened, alongside
     "no change" and the statistical driver model on the same dates.

Caveat shown in the UI: the LLM was trained on text written after many of these
dates, so it may recall what happened. It is told to use only the headlines and
every move must cite one, but some hindsight can't be ruled out. The forward
scoreboard (predictions logged from today) is the clean test.

    python -m src.ai_backtest            # ~60 LLM calls, cached per date
"""
import json
import math
import statistics
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date

from src import ai_scenario, drivers, news
from src.config import PROCESSED_DIR
from src.market import commodity_history, fred_series
from src.valuation import long_run_price

OUT = PROCESSED_DIR / "ai_backtest.json"
CACHE = PROCESSED_DIR / "ai_backtest_cache"


def _quarter_ends(start_year: int = 2019) -> list[date]:
    today = date.today()
    out = []
    for y in range(start_year, today.year + 1):
        for m, d in ((3, 31), (6, 30), (9, 30), (12, 31)):
            dt = date(y, m, d)
            # need 12 months of realised prices afterwards
            if (today.year - dt.year) * 12 + today.month - dt.month >= 13:
                out.append(dt)
    return out


def _month(d: date) -> str:
    return f"{d.year}-{d.month:02d}"


def _add(month: str, k: int) -> str:
    y, m = int(month[:4]), int(month[5:7]) - 1 + k
    return f"{y + m // 12}-{m % 12 + 1:02d}"


def one(key: str, as_of: date, hist: dict, cpi: dict) -> dict | None:
    """AI pick as it would have been made at `as_of` (cached)."""
    CACHE.mkdir(parents=True, exist_ok=True)
    path = CACHE / f"{key}_{as_of.isoformat()}.json"
    if path.exists():
        return json.loads(path.read_text())
    month = _month(as_of)
    info = drivers.analyse(key, as_of=month)
    if not info or not info.get("drivers"):
        return None
    prices = {d[:7]: c for d, c in zip(hist["dates"], hist["close"])}
    spot = prices.get(month)
    heads = news.fetch(key, days=30, as_of=as_of)
    if not spot or len(heads) < 10:
        return None
    lr = long_run_price(hist, cpi, month)
    view = ai_scenario.ai_view(key, info, spot, hist["label"], hist["unit"], lr, heads, as_of, past=True)
    hz = (info.get("forecast") or {}).get("horizons", {}).get("12")
    rec = {
        "commodity": key, "as_of": as_of.isoformat(), "spot": spot,
        "ai_price": view["price"], "ai_change": view["change"], "confidence": view["confidence"],
        "summary": view["summary"],
        "drivers": {k: v["change"] for k, v in view["drivers"].items()}, "other": view["other"]["change"],
        "published_forecasts": view["published_forecasts"],
        "driver_model_price": spot * math.exp(hz) if hz is not None else None,
        "n_headlines": len(heads),
        "sample_headlines": [{"date": h["date"], "source": h["source"], "title": h["title"]} for h in heads[:8]],
        "actual_price": prices.get(_add(month, 12)),
    }
    path.write_text(json.dumps(rec))
    return rec


def _score(rows: list[dict], key_price: str) -> dict:
    rows = [r for r in rows if r.get(key_price) and r.get("actual_price")]
    if not rows:
        return {"n": 0}
    errs = [abs(r[key_price] / r["actual_price"] - 1) for r in rows]
    dirs = [(r[key_price] > r["spot"]) == (r["actual_price"] > r["spot"])
            for r in rows if abs(r[key_price] / r["spot"] - 1) > 1e-9]
    return {"n": len(rows), "mape": statistics.mean(errs),
            "direction_hit_rate": statistics.mean(dirs) if dirs else None}


def run(keys=("copper", "gold")) -> dict:
    cpi = fred_series("CPIAUCSL")
    out = {"generated": date.today().isoformat(), "commodities": {}}
    for key in keys:
        hist = commodity_history(key)
        hist = {"dates": hist["dates"], "close": hist["close"], "label": hist["label"], "unit": hist["unit"]}
        dates = _quarter_ends()
        with ThreadPoolExecutor(max_workers=3) as ex:
            rows = [r for r in ex.map(lambda d: _safe(key, d, hist, cpi), dates) if r]
        for r in rows:
            r["no_change_price"] = r["spot"]
        out["commodities"][key] = {
            "rows": sorted(rows, key=lambda r: r["as_of"]),
            "score": {"ai_pick": _score(rows, "ai_price"),
                      "no_change": _score(rows, "no_change_price"),
                      "driver_model": _score(rows, "driver_model_price")},
        }
        print(f"{key}: {len(rows)} dates")
    out["caveats"] = [
        "Headlines come from Google News for the 30 days before each date; coverage of older years is thinner.",
        "The AI was trained on text written after many of these dates and may recall what happened next, "
        "which would flatter its score. It is told to use only the headlines and must cite one for every move.",
        "Quarterly dates since 2019: a small sample. Treat differences of a few points as noise.",
        "The forward scoreboard (predictions logged from today onward) is the clean test.",
    ]
    OUT.write_text(json.dumps(out))
    return out


def _safe(key, d, hist, cpi):
    try:
        return one(key, d, hist, cpi)
    except Exception as e:
        print(f"  {key} {d}: {e}")
        return None


if __name__ == "__main__":
    run(tuple(sys.argv[1:]) or ("copper", "gold"))
