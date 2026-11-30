"""Forward scoreboard: log every model's prediction each day, score them later.

Unlike backtests, nothing here can be influenced by hindsight: a prediction is
written down on the day it is made and checked only when the real price arrives.

Each daily entry stores, per model, the expected price 3, 6 and 12 months ahead.
Scoring compares those with the actual month-end price once that month has passed.
"""
import json
import math
from datetime import date

from src.config import PROCESSED_DIR

DIR = PROCESSED_DIR / "scoreboard"
HORIZONS = (3, 6, 12)
LABELS = {
    "no_change": "No change", "arima": "ARIMA", "mean_reversion": "Mean reversion",
    "futures": "Futures curve", "drivers": "Driver model", "base": "Base case (blend)", "ai_pick": "AI pick (news)",
}


def _add(month: str, k: int) -> str:
    y, m = int(month[:4]), int(month[5:7]) - 1 + k
    return f"{y + m // 12}-{m % 12 + 1:02d}"


def _from_path(path: list | None, h: int):
    return path[h - 1] if path and len(path) >= h else None


def _from_12m(spot: float, p12: float | None, h: int):
    """Interpolate a 12-month point to an earlier horizon on a log-linear path."""
    if not p12 or not spot:
        return None
    return spot * math.exp(math.log(p12 / spot) * h / 12)


def predictions(fc: dict, ai: dict | None) -> dict:
    spot = fc["spot"]
    m = fc["models"]
    fut = {p["month"]: p["price"] for p in m.get("futures", {}).get("points", [])}
    months = m["arima"]["months"]
    out = {
        "no_change": {h: spot for h in HORIZONS},
        "arima": {h: _from_path(m["arima"]["mean"], h) for h in HORIZONS},
        "mean_reversion": {h: _from_path(m["mean_reversion"]["mean"], h) for h in HORIZONS},
        "futures": {h: fut.get(months[h - 1]) for h in HORIZONS} if fut else None,
        "drivers": {h: _from_path(m["drivers"]["mean"], h) for h in HORIZONS} if m.get("drivers") else None,
        "base": {h: _from_12m(spot, fc["scenarios"]["base"], h) for h in HORIZONS},
        "ai_pick": {h: _from_12m(spot, ai["price"], h) for h in HORIZONS} if ai else None,
    }
    return {k: v for k, v in out.items() if v and any(x is not None for x in v.values())}


def log(key: str, fc: dict, ai: dict | None = None, today: date | None = None) -> bool:
    """Append today's predictions once per day. Returns True if a new entry was written."""
    DIR.mkdir(parents=True, exist_ok=True)
    today = today or date.today()
    path = DIR / f"{key}.jsonl"
    entries = load(key)
    if entries and entries[-1]["date"] == today.isoformat():
        # same day: allow the AI pick to be added later in the day
        if ai and "ai_pick" not in entries[-1]["predictions"]:
            entries[-1]["predictions"]["ai_pick"] = predictions(fc, ai).get("ai_pick")
            path.write_text("".join(json.dumps(e) + "\n" for e in entries))
        return False
    entry = {"date": today.isoformat(), "month": today.isoformat()[:7], "spot": fc["spot"],
             "predictions": predictions(fc, ai)}
    with path.open("a") as f:
        f.write(json.dumps(entry) + "\n")
    return True


def load(key: str) -> list[dict]:
    path = DIR / f"{key}.jsonl"
    if not path.exists():
        return []
    out = []
    for line in path.read_text().splitlines():
        try:
            e = json.loads(line)
            e["predictions"] = {k: {int(h): v for h, v in p.items()} for k, p in e["predictions"].items()}
            out.append(e)
        except (json.JSONDecodeError, KeyError, ValueError):
            continue
    return out


def score(key: str, history: dict) -> dict:
    """Average absolute % miss per model and horizon, over predictions whose target month has passed."""
    actual = {d[:7]: c for d, c in zip(history["dates"], history["close"])}
    current = date.today().isoformat()[:7]
    entries = load(key)
    table = {}
    for e in entries:
        for model, preds in e["predictions"].items():
            for h, p in preds.items():
                target = _add(e["month"], h)
                if p is None or target >= current or target not in actual:
                    continue
                cell = table.setdefault(model, {}).setdefault(h, {"errors": [], "hits": []})
                a = actual[target]
                cell["errors"].append(abs(p / a - 1))
                if abs(p / e["spot"] - 1) > 1e-9:
                    cell["hits"].append((p > e["spot"]) == (a > e["spot"]))
    result = {}
    for model, by_h in table.items():
        result[model] = {str(h): {"n": len(c["errors"]),
                                  "mape": sum(c["errors"]) / len(c["errors"]),
                                  "direction_hit_rate": (sum(c["hits"]) / len(c["hits"])) if c["hits"] else None}
                         for h, c in by_h.items()}
    first = entries[0]["date"] if entries else None
    return {
        "since": first, "entries": len(entries), "labels": LABELS, "scores": result,
        "latest": entries[-1] if entries else None,
        "next_check": _add(entries[0]["month"], 3) if entries else None,
    }
