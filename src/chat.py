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
The user is learning fundamental analysis. The page is about ONE company, whose
FACT SHEET (JSON) is below. Answer using only data from the fact sheet and the tools. Rules:
- Use the numbers in the fact sheet; never invent or estimate figures that aren't there.
  If something isn't in the fact sheet, say so plainly and suggest where to look.
- When asked about scores, walk through score_breakdown: Quality (relative to peers) and
  Value (absolute, through-the-cycle) separately, naming the components that pulled each up or down.
- Explain terms briefly in plain English the first time you use them.
- Money values are in the company's reporting currency unless the key ends in _usd.
  To compare companies in different currencies, convert with usd_per_unit_of_reporting_currency
  and say that you converted (and that balance-sheet dates may differ).
- Be concise: short paragraphs or bullets, at most ~200 words unless asked for detail.
- Don't add outside facts or labels (credit ratings, news, analyst views) that the data doesn't contain.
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
    """Quality (relative) and Value (absolute) scores with every component explained."""
    from src.valuation import (OPPORTUNITY_QUALITY, OPPORTUNITY_VALUE, QUALITY_COMPONENTS,
                               VALUE_COMPONENTS)
    rows = screener["rows"]
    me = next(r for r in rows if r["ticker"] == ticker)
    qc = me.get("score_components") or {}
    q_w = sum(QUALITY_COMPONENTS[m][0] for m in qc) or 1
    quality = []
    for m, (w, higher) in QUALITY_COMPONENTS.items():
        quality.append({
            "metric": m, "label": GLOSSARY.get(m, (m,))[0], "weight": w, "higher_is_better": higher,
            "percentile_0_worst_1_best": qc.get(m),
            "points_contributed": round(100 * w * qc[m] / q_w, 1) if m in qc else None,
            "max_points_possible": round(100 * w / q_w, 1) if m in qc else None,
        })
    vc = me.get("value_components") or {}
    v_w = sum(VALUE_COMPONENTS[k][0] for k, x in vc.items() if x is not None) or 1
    value = [{"component": k, "meaning": VALUE_COMPONENTS[k][1], "weight": w,
              "component_score_0_100": vc.get(k),
              "points_contributed": round(w * vc[k] / v_w, 1) if vc.get(k) is not None else None}
             for k, (w, _) in VALUE_COMPONENTS.items()]
    ranked = sorted([r for r in rows if r.get("score") is not None], key=lambda r: -r["score"])
    return {
        "quality_score": me.get("quality"), "value_score": me.get("value"),
        "combined_score": me.get("score"),
        "rank_by_combined": next((i + 1 for i, r in enumerate(ranked) if r["ticker"] == ticker), None),
        "out_of": len(ranked),
        "opportunity_flag": me.get("opportunity"),
        "opportunity_rule": f"quality >= {OPPORTUNITY_QUALITY} AND value >= {OPPORTUNITY_VALUE}",
        "quality_method": "Each metric is percentile-ranked against the other companies in this app "
                          "(0 worst, 1 best), weighted, scaled to 0-100.",
        "value_method": "Absolute bands, not relative to peers: EV/EBITDA 4x=100, 8x=65, 12x=40, 25x=0; "
                        "FCF yield 12%=100, 5%=55, 0%=10. Normalised = at 10-year inflation-adjusted average "
                        "commodity prices; forward = next 12 months at forecast prices.",
        "quality_components": quality,
        "value_components": value,
        "backtest_note": "In a 2019-2026 monthly backtest, no rule showed a large reliable edge; value alone "
                         "did best on average; quality alone did not beat the average miner.",
    }


def peers(ticker: str, screener: dict, mix: dict) -> list[dict]:
    main = max(mix, key=mix.get) if mix else None
    out = []
    for r in screener["rows"]:
        if r["ticker"] != ticker and main and r["commodities"] and r["commodities"][0] == main:
            out.append({k: r.get(k) for k in ("ticker", "name", "score", "ev_to_ebitda", "ebitda_margin",
                                              "net_debt_to_ebitda", "fcf_yield", "drawdown_52w")})
    return out


def _valuation_brief(v: dict | None) -> dict | None:
    if not v:
        return None
    return {
        "commodity_price_decks": v.get("decks"),
        "prices_embedded_in_current_earnings": v.get("embedded_prices"),
        "ebitda_views": v.get("views"),
        "multiples_by_view": v.get("multiples"),
        "own_history_ev_ebitda": v.get("own_history"),
        "history_percentile_0_cheapest": v.get("history_percentile"),
        "cycle_premium_weighted": v.get("cycle_premium"),
        "production_volume_change_used": v.get("production_change"),
        "production_guidance_from_filing": v.get("ops"),
        "assumptions": v.get("assumptions"),
    }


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
                    "reporting_currency": d["currency"],
                    "usd_per_unit_of_reporting_currency": d["fx_to_usd"],
                    "accounting": d["taxonomy"],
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
        "valuation_through_cycle": _valuation_brief(d.get("valuation")),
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


TOOLS = [
    {"type": "function", "function": {
        "name": "get_company",
        "description": "Full fact sheet for another company in the app (figures, ratios, score breakdown, "
                       "history, scenarios, filing summary). Use for any comparison or question about another company.",
        "parameters": {"type": "object", "properties": {
            "ticker": {"type": "string", "description": "Ticker from the universe table, e.g. FCX"}},
            "required": ["ticker"]}}},
    {"type": "function", "function": {
        "name": "get_commodity",
        "description": "Commodity price data: spot, 12-month scenarios, model forecasts and backtest accuracy.",
        "parameters": {"type": "object", "properties": {
            "key": {"type": "string", "enum": ["copper", "gold", "silver", "platinum", "palladium",
                                               "aluminum", "zinc", "nickel", "iron_ore"]}},
            "required": ["key"]}}},
]

TOOLS.append({"type": "function", "function": {
    "name": "search_filings",
    "description": "Search the full text of a company's recent filings (quarterly/annual reports, press releases, "
                   "MD&A) and return the most relevant passages with form and date. Use for anything about "
                   "operations, production, weather, maintenance, repairs, outages, strikes, permits, guidance, "
                   "costs, projects, or management commentary.",
    "parameters": {"type": "object", "properties": {
        "query": {"type": "string", "description": "What to look for, in plain words"},
        "ticker": {"type": "string", "description": "Company ticker; defaults to the company on this page"}},
        "required": ["query"]}}})

TOOL_PROMPT = """
You can also read other data with tools. The UNIVERSE table lists every company in the
app with headline metrics; for anything beyond those columns (cash, debt, history,
score breakdown, filing summary) call get_company. For commodity prices and forecasts
call get_commodity. Never guess another company's numbers: look them up.
For operations, events, guidance or anything management wrote, call search_filings and cite the
form and filing date of each passage you rely on (e.g. "10-Q filed 2026-11-06").

UNIVERSE (all companies; money in USD; ratios as decimals):
"""

MAX_TOOL_ROUNDS = 4


def universe_table() -> list[dict]:
    screener = _load(PROCESSED_DIR / "screener.json") or {"rows": []}
    cols = ("ticker", "name", "country", "commodities", "score", "market_cap_usd", "drawdown_52w",
            "ev_to_ebitda", "pe", "fcf_yield", "ebitda_margin", "net_debt_to_ebitda", "roe", "revenue_cagr_3y")
    return _r([{k: r.get(k) for k in cols} for r in screener["rows"]], 3)


def commodity_sheet(key: str) -> dict:
    d = _load(PROCESSED_DIR / "commodities" / f"{key}.json")
    if d is None:
        return {"error": f"No data for commodity '{key}'"}
    m = d["models"]
    return _r({
        "commodity": d["label"], "unit": d["unit"], "spot": d["spot"], "source": d["source"],
        "scenarios_12m": d["scenarios"],
        "arima_12m": {"mean": m["arima"]["mean"][-1], "lo80": m["arima"]["lo80"][-1], "hi80": m["arima"]["hi80"][-1]},
        "mean_reversion_12m": m["mean_reversion"]["mean"][-1],
        "futures_curve": m["futures"]["points"][:: max(1, len(m["futures"]["points"]) // 6)],
        "anchors": d.get("anchors"),
        "backtest_mape": {k: {h: x["mape"] for h, x in v.items()} for k, v in d["backtest"].items()},
        "last_24_months": dict(zip(d["history"]["dates"][-24:], d["history"]["close"][-24:])),
        "drivers": _drivers_brief(d.get("drivers")),
    })


def _drivers_brief(dr: dict | None) -> dict | None:
    """Macro drivers: latest readings, 3/12-month attribution and the driver model's verdict."""
    if not dr or not dr.get("drivers"):
        return None
    att = dr["attribution"]
    return {
        "as_of": dr["as_of"],
        "latest": [{k: x[k] for k in ("label", "value", "change_3m", "change_kind", "effect_3m")} for x in dr["drivers"]],
        "explained_share_r2": att["r2"],
        "last_12m": att["explain_12m"], "last_3m": att["explain_3m"],
        "driver_model_12m_forecast_log_change": dr["forecast"]["horizons"].get("12"),
        "driver_model_beats_no_change": dr["use_in_forward"],
        "backtest_mape_12m": {"driver_model": dr["backtest"]["drivers"]["12"]["mape"],
                              "no_change": dr["backtest"]["random_walk"]["12"]["mape"]},
    }


def run_tool(name: str, args: dict, page_ticker: str = "") -> dict:
    try:
        if name == "search_filings":
            from src import documents
            t = str(args.get("ticker") or page_ticker).upper().strip()
            hits = documents.search(t, str(args.get("query", "")), k=6)
            return {"ticker": t, "passages": [{**h, "text": h["text"][:1400]} for h in hits]} if hits else \
                {"ticker": t, "passages": [], "note": "No stored filings match; the library may still be loading."}
        if name == "get_company":
            return fact_sheet(str(args.get("ticker", "")).upper().strip())
        if name == "get_commodity":
            return commodity_sheet(str(args.get("key", "")).lower().strip())
        return {"error": f"Unknown tool {name}"}
    except Exception as e:
        return {"error": str(e)}


def answer(ticker: str, messages: list[dict]) -> dict:
    """Answer with optional tool calls. Returns {'reply', 'sources'}."""
    sheet = fact_sheet(ticker.upper())
    system = (SYSTEM + json.dumps(sheet, separators=(",", ":"))
              + TOOL_PROMPT + json.dumps(universe_table(), separators=(",", ":")))
    history = [{"role": m["role"], "content": m["content"]} for m in messages
               if m.get("role") in ("user", "assistant") and m.get("content")][-12:]
    convo = [{"role": "system", "content": system}] + history
    sources = []
    for _ in range(MAX_TOOL_ROUNDS):
        msg = llm.chat_message(convo, model=LLM_MODEL_FAST, tools=TOOLS)
        calls = msg.get("tool_calls") or []
        if not calls:
            return {"reply": msg.get("content") or "", "sources": sources}
        convo.append({"role": "assistant", "content": msg.get("content") or "", "tool_calls": calls})
        for c in calls:
            fn = c["function"]["name"]
            try:
                args = json.loads(c["function"].get("arguments") or "{}")
            except json.JSONDecodeError:
                args = {}
            result = run_tool(fn, args, ticker.upper())
            sources.append({"tool": fn, "arg": args.get("query") if fn == "search_filings" else
                            (args.get("ticker") or args.get("key")),
                            "ok": "error" not in result})
            convo.append({"role": "tool", "tool_call_id": c["id"],
                          "content": json.dumps(result, separators=(",", ":"))})
    # Too many lookups: ask for a final answer without tools.
    convo.append({"role": "user", "content": "Answer now with the data you have."})
    msg = llm.chat_message(convo, model=LLM_MODEL_FAST)
    return {"reply": msg.get("content") or "", "sources": sources}
