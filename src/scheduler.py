"""Background jobs for the hosted app.

Runs inside the web server process as a daemon thread, but each job is a
separate Python subprocess so its memory is released when it finishes
(important on small hosting plans).

  - first start: build the data, then the backtest
  - daily at REFRESH_HOUR_UTC: refresh prices, filings and AI summaries
  - weekly on Sunday: rerun the backtest
"""
import json
import os
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone

from src.config import DATA_DIR, LLM_API_KEY, PROCESSED_DIR

STATE_FILE = DATA_DIR / "scheduler.json"
REFRESH_HOUR_UTC = int(os.environ.get("REFRESH_HOUR_UTC", "11"))
_lock = threading.Lock()
state = {"running": None, "last_error": None, "last_pipeline": None, "last_backtest": None,
         "last_documents": None}


def _load():
    if STATE_FILE.exists():
        try:
            state.update({k: v for k, v in json.loads(STATE_FILE.read_text()).items() if k != "running"})
        except Exception:
            pass


def _save():
    STATE_FILE.write_text(json.dumps({k: v for k, v in state.items() if k != "running"}))


def _run(name: str, args: list[str]) -> bool:
    with _lock:
        state["running"] = name
        started = datetime.now(timezone.utc)
        try:
            p = subprocess.run([sys.executable, "-m", *args], capture_output=True, text=True, timeout=3 * 3600)
            ok = p.returncode == 0
            tail = (p.stdout + p.stderr).strip().splitlines()[-5:]
            print(f"[scheduler] {name} {'ok' if ok else 'FAILED'} in "
                  f"{(datetime.now(timezone.utc) - started).seconds}s: {' | '.join(tail)}", flush=True)
            state["last_error"] = None if ok else f"{name}: {' | '.join(tail)}"
            if ok:
                state[f"last_{name}"] = started.isoformat()
            return ok
        except Exception as e:
            state["last_error"] = f"{name}: {e}"
            return False
        finally:
            state["running"] = None
            _save()


def run_pipeline() -> bool:
    return _run("pipeline", ["src.pipeline"] + (["--llm"] if LLM_API_KEY else []))


def run_documents() -> bool:
    """Fetch new filings and extract their operations events (incremental), then supply data."""
    ok = _run("documents", ["src.documents"])
    _run("supply", ["src.supply"] + ([] if LLM_API_KEY else ["--no-llm"]))
    _run("smelters", ["src.smelters"])       # satellite heat: only the current month is re-read
    _run("cycle", ["src.cycle"])             # copper/gold cycle indicators (cheap, daily)
    if os.environ.get("EARTHDATA_TOKEN"):
        _run("mines", ["src.mines"])         # night lights: only months not yet stored
    return ok


def run_backtest() -> bool:
    ok = _run("backtest", ["src.backtest"])
    if LLM_API_KEY:   # AI-pick replay: cached per date, so only new quarter-ends cost anything
        _run("ai_backtest", ["src.ai_backtest"])
    return ok


def _data_outdated() -> bool:
    """True when there is no data yet, or it was built by an older version of the code."""
    from src.pipeline import DATA_VERSION
    path = PROCESSED_DIR / "screener.json"
    if not path.exists():
        return True
    try:
        return json.loads(path.read_text()).get("data_version") != DATA_VERSION
    except Exception:
        return True


def _loop():
    _load()
    if not (PROCESSED_DIR / "supply" / "copper_summary.json").exists():
        _run("supply", ["src.supply"] + ([] if LLM_API_KEY else ["--no-llm"]))
    if not (PROCESSED_DIR / "smelters" / "summary.json").exists():
        _run("smelters", ["src.smelters"])
    if not (PROCESSED_DIR / "cycle" / "gold.json").exists():
        _run("cycle", ["src.cycle"])
    if _data_outdated():
        run_pipeline()
    if not (state.get("last_documents") or ""):
        run_documents()
    if not (PROCESSED_DIR / "backtest.json").exists() or \
            (LLM_API_KEY and not (PROCESSED_DIR / "ai_backtest.json").exists()):
        run_backtest()
    while True:
        now = datetime.now(timezone.utc)
        today = now.date().isoformat()
        if now.hour >= REFRESH_HOUR_UTC and (state.get("last_pipeline") or "")[:10] != today:
            run_pipeline()
            run_documents()
            if now.weekday() == 6 and (state.get("last_backtest") or "")[:10] != today:
                run_backtest()
        time.sleep(600)


def start():
    threading.Thread(target=_loop, name="scheduler", daemon=True).start()


def trigger_refresh() -> bool:
    """Run the pipeline now in the background. False if a job is already running."""
    if state["running"]:
        return False
    threading.Thread(target=run_pipeline, daemon=True).start()
    return True
