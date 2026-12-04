"""HTTP API + static web UI.

Run:  uvicorn src.api:app --reload --port 8000   then open http://localhost:8000
"""
import base64
import hmac
import json
import os
from datetime import datetime, timezone

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles

from src import glossary, llm, scheduler
from src.llm import LLMError
from src.config import PROCESSED_DIR, ROOT
from src.universe import COMMODITIES

app = FastAPI(title="Filing Agent", version="0.1")
WEB = ROOT / "web"
APP_PASSWORD = os.environ.get("APP_PASSWORD", "")
OPEN_PATHS = {"/healthz", "/favicon.ico"}


@app.middleware("http")
async def password_gate(request: Request, call_next):
    """HTTP Basic auth when APP_PASSWORD is set (any username). Protects the LLM budget."""
    if APP_PASSWORD and request.url.path not in OPEN_PATHS:
        header = request.headers.get("authorization", "")
        ok = False
        if header.lower().startswith("basic "):
            try:
                _, _, pw = base64.b64decode(header[6:]).decode().partition(":")
                ok = hmac.compare_digest(pw, APP_PASSWORD)
            except Exception:
                ok = False
        if not ok:
            return PlainTextResponse("Password required", status_code=401,
                                     headers={"WWW-Authenticate": 'Basic realm="Filing Agent"'})
    return await call_next(request)


@app.on_event("startup")
def _start_jobs():
    if os.environ.get("ENABLE_SCHEDULER") == "1":
        scheduler.start()


@app.get("/favicon.ico")
def favicon():
    from fastapi.responses import Response
    return Response(status_code=204)


@app.get("/healthz")
def healthz():
    return {"ok": True}


def _read(path):
    if not path.exists():
        if scheduler.state.get("running"):
            raise HTTPException(503, "Data is being prepared (first start takes a few minutes). Refresh shortly.")
        raise HTTPException(404, "Not found — run `python -m src.pipeline` first")
    return json.loads(path.read_text())


@app.get("/api/screener")
def screener():
    return _read(PROCESSED_DIR / "screener.json")


@app.get("/api/company/{ticker}")
def company(ticker: str):
    return _read(PROCESSED_DIR / "companies" / f"{ticker.upper()}.json")


@app.get("/api/commodities")
def commodities():
    out = []
    for key, c in COMMODITIES.items():
        p = PROCESSED_DIR / "commodities" / f"{key}.json"
        if p.exists():
            d = json.loads(p.read_text())
            out.append({"key": key, "label": c["label"], "unit": c["unit"], "spot": d["spot"],
                        "scenarios": d["scenarios"], "has_curve": bool(d["models"]["futures"]["points"]),
                        "deck": d.get("deck")})
    return out


@app.get("/api/commodity/{key}")
def commodity(key: str):
    return _read(PROCESSED_DIR / "commodities" / f"{key}.json")


@app.get("/api/commodity/{key}/time-travel")
def commodity_time_travel(key: str, months_back: int = 6):
    if key not in COMMODITIES:
        raise HTTPException(404, "Unknown commodity")
    from src.forecast import time_travel
    return time_travel(key, months_back)


@app.get("/api/backtest")
def backtest():
    return _read(PROCESSED_DIR / "backtest.json")


@app.post("/api/scenario")
def scenario(body: dict):
    """Driver what-if: {"commodity": "copper", "changes": {"dollar": 0.05, ...}} or {"price": 4.2}.
    Returns the implied 12-month price and how each exposed company's valuation changes."""
    from src import drivers
    from src.valuation import opportunity, revalue
    key = body.get("commodity")
    fc_path = PROCESSED_DIR / "commodities" / f"{key}.json"
    if key not in COMMODITIES or not fc_path.exists():
        raise HTTPException(404, "Unknown commodity")
    fc = json.loads(fc_path.read_text())
    info = fc.get("drivers") or {}
    spot = fc["spot"]
    if body.get("price"):
        price = float(body["price"])
    elif info.get("attribution"):
        changes = {k: float(v) for k, v in (body.get("changes") or {}).items() if v not in (None, "")}
        other = changes.pop("other", 0.0)     # supply/other factors: direct % price effect
        att = info["attribution"]
        price = drivers.scenario_price(spot, att.get("betas_12m") or att["betas"], changes) * (1 + other)
    else:
        raise HTTPException(400, "No driver model for this commodity; send a price instead")
    scr = _read(PROCESSED_DIR / "screener.json")
    rows = {r["ticker"]: r for r in scr["rows"]}
    out = []
    for p in sorted((PROCESSED_DIR / "companies").glob("*.json")):
        c = json.loads(p.read_text())
        share = (c.get("mix") or {}).get(key, 0)
        if share <= 0:
            continue
        base = revalue(c, {})
        new = revalue(c, {key: price})
        if not base or not new:
            continue
        r = rows.get(c["ticker"], {})
        out.append({"ticker": c["ticker"], "name": c["name"], "share": share, "quality": r.get("quality"),
                    "value_now": r.get("value"), "value_scenario": new["value_score"],
                    "fwd_ev_now": base["forward_ev_to_ebitda"], "fwd_ev_scenario": new["forward_ev_to_ebitda"],
                    "ebitda_change": (new["forward_ebitda"] / base["forward_ebitda"] - 1)
                    if base["forward_ebitda"] and base["forward_ebitda"] > 0 and new["forward_ebitda"] is not None else None,
                    "opportunity_scenario": opportunity(r.get("quality"), new["value_score"])})
    out.sort(key=lambda x: -x["share"])
    return {"commodity": key, "spot": spot, "price": price, "change": price / spot - 1, "companies": out}


@app.get("/api/commodity/{key}/scoreboard")
def commodity_scoreboard(key: str):
    if key not in COMMODITIES:
        raise HTTPException(404, "Unknown commodity")
    from src import scoreboard
    from src.market import commodity_history
    h = commodity_history(key)
    return scoreboard.score(key, {"dates": h["dates"], "close": h["close"]})


@app.get("/api/ai-backtest")
def ai_backtest_results():
    return _read(PROCESSED_DIR / "ai_backtest.json")


@app.post("/api/ai-scenario/{key}")
def ai_scenario(key: str, force: bool = False):
    """Let the LLM set the scenario from today's news (cached per day)."""
    from src import ai_scenario as ai
    try:
        return ai.run(key, force=force)
    except ValueError as e:
        raise HTTPException(404, str(e))
    except RuntimeError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        raise HTTPException(502, f"AI scenario failed: {e}")


@app.post("/api/commodity/{key}/time-travel/ai")
def time_travel_ai(key: str, months_back: int):
    """Ask the AI what the news said at that past month-end (one LLM call, then cached)."""
    from src import ai_backtest
    from src.forecast import month_end, time_travel
    from src.market import commodity_history, fred_series
    if key not in ("copper", "gold"):
        raise HTTPException(404, "AI replay is available for copper and gold")
    if not llm.is_configured():
        raise HTTPException(400, "LLM not configured — set DEEPSEEK_API_KEY")
    as_of = time_travel(key, months_back)["as_of"]
    h = commodity_history(key)
    hist = {"dates": h["dates"], "close": h["close"], "label": h["label"], "unit": h["unit"]}
    try:
        rec = ai_backtest.one(key, month_end(as_of), hist, fred_series("CPIAUCSL"))
    except (LLMError, RuntimeError) as e:
        raise HTTPException(400, str(e))
    if not rec:
        raise HTTPException(400, "Not enough news or data for that month")
    return time_travel(key, months_back)


@app.get("/api/supply/copper")
def supply_copper():
    return _read(PROCESSED_DIR / "supply" / "copper_summary.json")


@app.get("/api/supply/smelters")
def supply_smelters():
    return _read(PROCESSED_DIR / "smelters" / "summary.json")


@app.get("/api/picks")
def picks():
    """Reliable & cheap: backbone (fixed standards) + price check at three metal-price assumptions,
    plus market temperature (src/backbone.py)."""
    from src import backbone
    try:
        return backbone.summary()
    except Exception as e:
        raise HTTPException(503, f"Not available yet: {e}")


@app.get("/api/company/{ticker}/backbone")
def company_backbone(ticker: str):
    from src import backbone
    r = backbone.for_ticker(ticker)
    if r is None:
        raise HTTPException(404, f"No data for {ticker}")
    return r


@app.get("/api/cycle/{key}")
def cycle_indicators(key: str):
    """Physical-market state for copper/gold: curve, inventories, positioning, real yields..."""
    if key not in ("copper", "gold"):
        raise HTTPException(404, "Cycle indicators exist for copper and gold only")
    from src import cycle
    try:
        return cycle.get(key)
    except Exception as e:
        raise HTTPException(503, f"Cycle indicators not available yet: {e}")


@app.get("/api/supply/smelters/image")
def smelter_image(name: str, month: str | None = None):
    """Satellite picture of one smelter (latest clear look, or the clearest in `month`), cached."""
    import re
    from fastapi.responses import FileResponse
    from src import smelters
    if month and not re.fullmatch(r"\d{4}-\d{2}", month):
        raise HTTPException(400, "month must be YYYY-MM")
    if name not in {s["name"] for s in smelters.smelter_list()}:
        raise HTTPException(404, "Unknown smelter")
    tag = month or ("latest-" + datetime.now(timezone.utc).date().isoformat())
    out = PROCESSED_DIR / "smelters" / "images" / f"{smelters._site_path(name).stem}_{tag}.png"
    if not out.exists():
        for old in out.parent.glob(f"{smelters._site_path(name).stem}_latest-*.png") if not month else []:
            old.unlink(missing_ok=True)
        try:
            r = smelters.snapshot(name, month, out=out)
        except Exception as e:
            raise HTTPException(502, f"Imagery service failed: {e}")
        if not r:
            raise HTTPException(404, "No clear image found for that period")
    return FileResponse(out, media_type="image/png", headers={"Cache-Control": "max-age=86400"})


@app.get("/api/mines")
def mines_all():
    return _read(PROCESSED_DIR / "mines" / "summary.json")


@app.get("/api/implied")
def implied_all(commodity: str | None = None):
    """Commodity price each company's share price implies (computed from stored analyses)."""
    from src import implied
    return implied.all_implied(commodity)


@app.get("/api/company/{ticker}/implied")
def company_implied(ticker: str):
    from src import implied
    r = implied.for_ticker(ticker)
    if r is None:
        raise HTTPException(404, "Unknown company or no analysis yet")
    return r


@app.get("/api/company/{ticker}/sites")
def company_sites(ticker: str):
    from src import mines
    return {"sites": mines.for_ticker(ticker.upper())}


@app.get("/api/costs")
def costs_all():
    """Unit costs, margins and cost-curve position for every company (src/mine_metrics.py)."""
    from src import mine_metrics
    return mine_metrics.compute_universe()


@app.get("/api/company/{ticker}/costs")
def company_costs(ticker: str):
    from src import mine_metrics
    r = mine_metrics.for_ticker(ticker)
    if r is None:
        raise HTTPException(404, "Unknown company or no analysis yet")
    return r


@app.get("/api/glossary")
def get_glossary():
    return glossary.as_dict()


@app.get("/api/status")
def status():
    return {"llm_configured": llm.is_configured(),
            "refresh": {"running": bool(scheduler.state.get("running")), "job": scheduler.state.get("running"),
                        "last_error": scheduler.state.get("last_error"),
                        "last_pipeline": scheduler.state.get("last_pipeline"),
                        "last_backtest": scheduler.state.get("last_backtest")}}


@app.post("/api/company/{ticker}/analyze")
def analyze_filing(ticker: str, force: bool = False):
    data = company(ticker)
    if not llm.is_configured():
        raise HTTPException(400, "LLM not configured — set DEEPSEEK_API_KEY and restart the server")
    try:
        result = llm.summarize_latest_filing(data["ticker"], data["cik"], data["name"], force=force)
    except LLMError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        raise HTTPException(502, f"LLM call failed: {e}")
    data["llm"] = result
    (PROCESSED_DIR / "companies" / f"{data['ticker']}.json").write_text(json.dumps(data, default=str))
    return result


@app.get("/api/company/{ticker}/documents")
def company_documents(ticker: str):
    from src import documents
    t = ticker.upper()
    return {"documents": documents.manifest(t), "timeline": documents.timeline(t)}


@app.get("/api/company/{ticker}/search")
def company_search(ticker: str, q: str, k: int = 8):
    from src import documents
    return {"query": q, "results": documents.search(ticker.upper(), q, k=min(k, 20))}


@app.post("/api/company/{ticker}/chat")
def company_chat(ticker: str, body: dict):
    if not llm.is_configured():
        raise HTTPException(400, "LLM not configured — set DEEPSEEK_API_KEY and restart the server")
    from src import chat
    messages = body.get("messages") or []
    if not messages or messages[-1].get("role") != "user":
        raise HTTPException(400, "Send at least one user message")
    try:
        return chat.answer(ticker, messages)
    except ValueError as e:
        raise HTTPException(404, str(e))
    except LLMError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        raise HTTPException(502, f"Chat failed: {e}")


@app.get("/api/holdings")
def get_holdings():
    from src import holdings
    return {"holdings": holdings.evaluate(),
            "rules": {"sell": ["Opportunity flag lost (Quality or Value below 60)",
                               f"Value below {holdings.SELL_VALUE_BELOW}",
                               "Caution: in the wider backtest, random sells at the same rate did about as well — "
                               "these limit drawdowns more than they time exits"],
                      "review": ["Latest filing: guidance cut, closure, impairment or financing stress",
                                 "High leverage or negative free cash flow two years running",
                                 "New filing since purchase"],
                      "warning": ["Commodities >40% above long-run prices",
                                  "Share price assumes the metal ≥20% above today's price (implied price)"]}}


@app.post("/api/holdings")
def add_holding(body: dict):
    from src import holdings
    try:
        return holdings.add(body.get("ticker", ""), body.get("buy_date", ""), float(body.get("price") or 0),
                            float(body.get("shares") or 0), body.get("note", ""))
    except (ValueError, TypeError) as e:
        raise HTTPException(400, f"Invalid holding: {e}")


@app.delete("/api/holdings/{item_id}")
def delete_holding(item_id: str):
    from src import holdings
    if not holdings.remove(item_id):
        raise HTTPException(404, "Holding not found")
    return {"deleted": item_id}


@app.post("/api/refresh")
def refresh():
    if not scheduler.trigger_refresh():
        return {"started": False, "reason": "a job is already running"}
    return {"started": True}


app.mount("/static", StaticFiles(directory=WEB), name="static")


@app.get("/")
def index():
    return FileResponse(WEB / "index.html")
