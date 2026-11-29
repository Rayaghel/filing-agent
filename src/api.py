"""HTTP API + static web UI.

Run:  uvicorn src.api:app --reload --port 8000   then open http://localhost:8000
"""
import json
import threading

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from src import glossary, llm, pipeline
from src.config import PROCESSED_DIR, ROOT
from src.universe import COMMODITIES

app = FastAPI(title="Filing Agent", version="0.1")
WEB = ROOT / "web"
_refresh_lock = threading.Lock()
_refresh_state = {"running": False, "last_error": None}


def _read(path):
    if not path.exists():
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


@app.get("/api/glossary")
def get_glossary():
    return glossary.as_dict()


@app.get("/api/status")
def status():
    return {"llm_configured": llm.is_configured(), "refresh": _refresh_state}


@app.post("/api/company/{ticker}/analyze")
def analyze_filing(ticker: str, force: bool = False):
    data = company(ticker)
    if not llm.is_configured():
        raise HTTPException(400, "LLM not configured — set DEEPSEEK_API_KEY and restart the server")
    try:
        result = llm.summarize_latest_filing(data["ticker"], data["cik"], data["name"], force=force)
    except Exception as e:
        raise HTTPException(502, f"LLM call failed: {e}")
    data["llm"] = result
    (PROCESSED_DIR / "companies" / f"{data['ticker']}.json").write_text(json.dumps(data, default=str))
    return result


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
    except Exception as e:
        raise HTTPException(502, f"Chat failed: {e}")


@app.post("/api/refresh")
def refresh():
    if _refresh_state["running"]:
        return {"started": False, "reason": "already running"}

    def job():
        with _refresh_lock:
            _refresh_state["running"] = True
            try:
                pipeline.run()
                _refresh_state["last_error"] = None
            except Exception as e:  # pragma: no cover
                _refresh_state["last_error"] = str(e)
            finally:
                _refresh_state["running"] = False

    threading.Thread(target=job, daemon=True).start()
    return {"started": True}


app.mount("/static", StaticFiles(directory=WEB), name="static")


@app.get("/")
def index():
    return FileResponse(WEB / "index.html")
