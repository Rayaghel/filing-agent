"""Your positions and their sell signals.

Each holding gets a status, worst first:
  SELL    - an exit rule fired:
              * the opportunity flag is lost (Quality or Value below 60)
              * Value below 40 — the stock is no longer cheap on long-run prices
            Caution: in the 45-company 2017-2026 backtest, random sells at the same rate did
            about as well as these rules (see the backtest page "Luck check"). Treat them as
            risk control (they cut the worst drawdown), not as proven timing.
  REVIEW  - something may have broken the investment case; read before acting:
              * the latest filing shows a guidance cut, a suspended/closed operation,
                a large impairment or financing stress (read by the LLM, with quotes)
              * high leverage or two years of negative free cash flow
              * a new filing arrived since you bought
  HOLD    - none of the above
Warnings (not signals): earnings riding a commodity price peak (consider trimming); the share
price assumes the metal >= 20% above spot (the one screen that held up in the wider backtest).

Holdings are stored as JSON on the data disk; this is a single-user app.
"""
import json
import uuid
from datetime import date

from src.config import DATA_DIR, PROCESSED_DIR

FILE = DATA_DIR / "holdings.json"
SELL_VALUE_BELOW = 40
OPPORTUNITY_MIN = 60
CYCLE_TRIM = 0.40
IMPLIED_DEAR = 0.20


def load() -> list[dict]:
    if FILE.exists():
        try:
            return json.loads(FILE.read_text())
        except json.JSONDecodeError:
            return []
    return []


def save(items: list[dict]) -> None:
    FILE.write_text(json.dumps(items, indent=1))


def add(ticker: str, buy_date: str, price: float, shares: float, note: str = "") -> dict:
    date.fromisoformat(buy_date)  # validates
    if price <= 0 or shares <= 0:
        raise ValueError("Price and shares must be positive")
    item = {"id": uuid.uuid4().hex[:10], "ticker": ticker.upper().strip(), "buy_date": buy_date,
            "price": float(price), "shares": float(shares), "note": note.strip()[:200]}
    items = load()
    items.append(item)
    save(items)
    return item


def remove(item_id: str) -> bool:
    items = load()
    kept = [i for i in items if i["id"] != item_id]
    save(kept)
    return len(kept) != len(items)


def _company(ticker):
    p = PROCESSED_DIR / "companies" / f"{ticker}.json"
    return json.loads(p.read_text()) if p.exists() else None


def _screener_row(ticker):
    p = PROCESSED_DIR / "screener.json"
    if not p.exists():
        return None
    return next((r for r in json.loads(p.read_text())["rows"] if r["ticker"] == ticker), None)


def _live_price(ticker: str) -> float | None:
    """Latest price (Yahoo, cached for an hour). Falls back to the last pipeline price."""
    try:
        from src.market import yahoo_series
        return yahoo_series(ticker, "5d", "1d", max_age_hours=1)["price"]
    except Exception:
        return None


def signals(holding: dict, company: dict | None, row: dict | None) -> dict:
    sell, review, warn = [], [], []
    if row:
        q, v = row.get("quality"), row.get("value")
        if row.get("opportunity") is False and q is not None and v is not None:
            weak = [f"Quality {q}" if q < OPPORTUNITY_MIN else None, f"Value {v}" if v < OPPORTUNITY_MIN else None]
            sell.append({"rule": "flag_lost", "text": f"No longer an opportunity: {' and '.join(w for w in weak if w)} "
                                                       f"below {OPPORTUNITY_MIN}"})
        if v is not None and v < SELL_VALUE_BELOW:
            sell.append({"rule": "expensive", "text": f"Expensive on long-run prices (Value {v} < {SELL_VALUE_BELOW})"})
        if row.get("cycle_premium") is not None and row["cycle_premium"] > CYCLE_TRIM:
            warn.append({"rule": "cycle", "text": f"Its commodities are {row['cycle_premium']:.0%} above long-run "
                                                  "prices — earnings may shrink; consider trimming"})
    if company:
        risks = (((company.get("llm") or {}).get("summary") or {}).get("thesis_risks")) or {}
        labels = {"guidance_cut": "Guidance cut", "operation_suspended_or_closed": "Operation suspended or closed",
                  "large_impairment": "Large impairment", "financing_stress": "Financing stress"}
        hits = [labels[k] for k in labels if str(risks.get(k)).lower() == "true"]
        if hits:
            ev = (risks.get("evidence") or [])[:2]
            filing = (company.get("llm") or {}).get("filing") or {}
            review.append({"rule": "thesis", "text": f"Latest filing ({filing.get('form', '')} {filing.get('filed', '')}): "
                                                     f"{', '.join(hits)}", "evidence": ev})
        for f in company.get("flags", []):
            if f["type"] == "bad" and ("leverage" in f["text"].lower() or "free cash flow" in f["text"].lower()):
                review.append({"rule": "fundamentals", "text": f["text"]})
        latest = company.get("latest_filing") or {}
        if latest.get("filed") and latest["filed"] > holding["buy_date"]:
            review.append({"rule": "new_filing", "text": f"New {latest.get('form')} filed {latest['filed']} since you bought"})
    try:   # the share price needs the metal to rise >= 20% (src/implied.py); see the backtest page
        from src import implied
        r = implied.for_ticker(holding["ticker"]) or {}
        g = r.get("implied_vs_spot_pct")
        if r.get("meaningful") and g is not None and g >= IMPLIED_DEAR:
            warn.append({"rule": "implied_dear", "text": (
                f"The share price assumes {r.get('commodity')} about {g:.0%} above today's price. In the 2022-2026 "
                "backtest, miners priced this way trailed their peers by roughly 20% over the next 12 months "
                "(consistent but based on ~4 independent years)")})
    except Exception:
        pass
    status = "sell" if sell else "review" if review else "hold"
    return {"status": status, "sell": sell, "review": review, "warnings": warn}


def evaluate() -> list[dict]:
    out = []
    for h in load():
        c = _company(h["ticker"])
        row = _screener_row(h["ticker"])
        price = _live_price(h["ticker"]) or ((c or {}).get("market") or {}).get("price")
        value = price * h["shares"] if price else None
        cost = h["price"] * h["shares"]
        out.append({
            **h,
            "name": (c or {}).get("name", h["ticker"]),
            "tracked": c is not None,
            "current_price": price,
            "market_value": value,
            "cost": cost,
            "gain": (value - cost) if value is not None else None,
            "gain_pct": (value / cost - 1) if value is not None else None,
            "quality": (row or {}).get("quality"), "value": (row or {}).get("value"),
            "opportunity": (row or {}).get("opportunity"),
            **signals(h, c, row),
        })
    order = {"sell": 0, "review": 1, "hold": 2}
    return sorted(out, key=lambda x: order[x["status"]])
