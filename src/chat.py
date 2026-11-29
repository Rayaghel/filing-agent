"""Per-company chat: answer questions about one company using only its data.

The model gets a compact JSON "fact sheet" (numbers, score breakdown, peers,
filing summary) and must answer from it. Uses the cheaper fast model.
"""
import json
import statistics

from src import llm
from src.config import LLM_MODEL_FAST, PROCESSED_DIR
from src.fundamentals import SCORE_COMPONENTS
from src.glossary import GLOSSARY

SYSTEM = """You are a patient analyst-tutor inside a mining-stock research app.
The user is learning fundamental analysis. Answer questions about ONE company
using ONLY the FACT SHEET below (JSON). Rules:
- Use the numbers in the fact sheet; never invent or estimate figures that aren't there.
  If something isn't in the fact sheet, say so plainly and suggest where to look.
- When asked about the score, walk through score_breakdown: which components
  pulled it up or down, the company's value vs the universe median, and the weights.
- Explain terms briefly in plain English the first time you use them.
- Money values are in the company's reporting currency unless the key ends in _usd.
- Be concise: short paragraphs or bullets, at most ~200 words unless asked for detail.
- This is education, not investment advice; don't tell the user to buy or sell.

FACT SHEET:
"""


def _r(v, nd=4):
    if isinstance(v, float):
        return round(v, nd)
    if isinstance(v, dict):
        return {k: _r(x, nd) for k, x in v.items() if x is not None}
    if isinstance(v, list):
        return [_r(x, nd) for x in v]
    return v


def _load(path):
    return json.loads(path.read_text()) if path.exists() else None


def score_breakdown(ticker: str, screener: dict) -> dict:
    rows = screener["rows"]
    me = next(r for r in rows if r["ticker"] == ticker)
    comps = me.get("score_components") or {}
    total_w = sum(SCORE_COMPONENTS[m][0] for m in comps)
    scored = sorted([r for r in rows if r.get("score") is not None], key=lambda r: -r["score"])
    rank = next((i + 1 for i, r in enumerate(scored) if r["ticker"] == ticker), None)
    parts = []
    for m, (w, higher) in SCORE_COMPONENTS.items():
        vals = [r.get(m) for r in rows if r.get(m) is not None]
        parts.append({
            "metric": m,
            "label": GLOSSARY[m][0],
            "weight": w,
            "higher_is_better": higher,
            "company_value": me.get(m),
            "universe_median": statistics.median(vals) if vals else None,
            "percentile_0_to_1": comps.get(m),
            "points_contributed": round(100 * w * comps[m] / total_w, 1) if m in comps else None,
            "max_points_possible": round(100 * w / total_w, 1) if m in comps else None,
            "note": None if m in comps else "missing data — excluded and remaining weights rescaled",
        })
    return {
        "score": me.get("score"),
        "rank": rank, "out_of": len(scored),
        "method": "Each metric gets a percentile from 0 (worst in this app's universe) to 1 (best), "
                  "multiplied by its weight; the weighted sum is scaled to 0-100.",
        "opportunity_flag": me.get("opportunity"),
        "opportunity_rule": "score >= 60 AND share price >= 25% below 52-week high",
        "components": parts,
    }


def peers(ticker: str, screener: dict, mix: dict) -> list[dict]:
    main = max(mix, key=mix.get) if mix else None
    out = []
    for r in screener["rows"]:
        if r["ticker"] != ticker and main and r["commodities"] and r["commodities"][0] == main:
            out.append({k: r.get(k) for k in ("ticker", "name", "score", "ev_to_ebitda", "ebitda_margin",
                                              "net_debt_to_ebitda", "fcf_yield", "drawdown_52w")})
    return out


def fact_sheet(ticker: str) -> dict:
    d = _load(PROCESSED_DIR / "companies" / f"{ticker}.json")
    if d is None:
        raise ValueError(f"No data for {ticker}")
    screener = _load(PROCESSED_DIR / "screener.json")
    keys = ["revenue", "cost_of_sales", "ebitda", "net_income", "operating_cash_flow", "capex",
            "free_cash_flow", "cash", "total_debt", "net_debt", "equity", "shares_outstanding"]
    annual = [{"period": "FY" + r["period"], **{k: r[k] for k in keys if k in r}}
              for r in d["annual"][-6:] if "revenue" in r]
    quarterly = [{"period": r["period"], **{k: r[k] for k in keys if k in r}}
                 for r in d["quarterly"][-5:] if "revenue" in r]
    llm_summary = (d.get("llm") or {}).get("summary")
    sheet = {
        "company": {"ticker": d["ticker"], "name": d["name"], "country": d["country"],
                    "reporting_currency": d["currency"], "accounting": d["taxonomy"],
                    "approx_revenue_mix": d["mix"]},
        "current_figures_basis": d["flows_basis"],
        "current_flows": d["flows"],
        "balance_sheet_basis": d["balance_basis"],
        "market": d["market"],
        "ratios": d["ratios"],
        "growth": d["growth"],
        "flags": [f["text"] for f in d["flags"]],
        "score_breakdown": score_breakdown(d["ticker"], screener) if screener else None,
        "peers_same_main_commodity": peers(d["ticker"], screener, d["mix"]) if screener else [],
        "commodity_sensitivity_per_10pct": d["sensitivity"],
        "price_scenarios_12m": d["scenarios"],
        "next_quarter_revenue_estimate": d["next_period"],
        "annual_history": annual,
        "recent_quarters": quarterly,
        "latest_filing_ai_summary": {"filing": (d.get("llm") or {}).get("filing", {}).get("form"),
                                     "filed": (d.get("llm") or {}).get("filing", {}).get("filed"),
                                     **(llm_summary or {})} if llm_summary else None,
        "data_notes": "Figures come from SEC XBRL filings. Revenue mix is approximate. "
                      "Next-quarter estimate is price effect only.",
    }
    return _r(sheet)


def answer(ticker: str, messages: list[dict]) -> str:
    sheet = fact_sheet(ticker.upper())
    history = [m for m in messages if m.get("role") in ("user", "assistant") and m.get("content")][-12:]
    return llm.chat(
        [{"role": "system", "content": SYSTEM + json.dumps(sheet, separators=(",", ":"))}] + history,
        model=LLM_MODEL_FAST, json_mode=False,
    )
