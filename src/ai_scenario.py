"""AI-set scenario: the LLM reads today's headlines and sets each driver slider.

Division of labour (same rule as elsewhere):
  - the LLM judges DIRECTION and rough SIZE of each driver over 12 months from the
    news, cites the headlines it used, and lists any published price forecasts;
  - the price itself is computed by the driver model's historical relationships
    (plus an explicit "other factors" adjustment for supply news the macro
    drivers can't see), so the arithmetic stays deterministic and auditable.
All outputs are clipped to the slider ranges and checked against the headlines.
"""
import json
import math
from datetime import date, datetime, timezone

from src import drivers, llm, news
from src.config import LLM_MODEL_SMART, PROCESSED_DIR

CACHE = PROCESSED_DIR / "ai_scenario"

# Slider ranges, in the units the scenario uses (fractions for % drivers, points otherwise).
RANGES = {
    "dollar": (-0.30, 0.30), "china_imports": (-0.30, 0.30), "us_industry": (-0.30, 0.30),
    "oil": (-0.30, 0.30), "vix": (-15.0, 30.0), "real_yield": (-2.0, 2.0), "inflation_exp": (-2.0, 2.0),
    "lme_stocks": (-0.50, 0.50),
    "other": (-0.30, 0.30),
}

SYSTEM = """You are a commodities strategist. From today's headlines you set a 12-month
scenario for a price model. Be calibrated: most drivers move modestly in a year; only use
large moves when several headlines clearly support them. If the news says nothing about a
driver, set 0. Cite headline ids for every non-zero value. Never invent headlines,
sources or numbers. Output valid JSON only."""

PAST_RULE = """
IMPORTANT: today is {today}. You must reason ONLY from the headlines provided, as an
analyst living on {today} would. Do not use anything you know about events after {today};
if you notice you are recalling later events, ignore them."""

PROMPT = """Commodity: {label} (spot {spot:.4g} {unit}; long-run average {long_run} {unit})
Today: {today}

The price model uses these drivers. Set each one's expected change over the NEXT 12 MONTHS.
{driver_lines}
- other: price effect (fraction, e.g. -0.05) of factors the drivers above don't capture:
  mine supply disruptions, smelter or inventory tightness, strikes, tariffs, positioning.
  Only non-zero when headlines describe such factors.

For reference, the statistical driver model (no news) currently expects {model_view} over 12 months.

HEADLINES (id | date | source | title):
{headlines}

Return JSON:
{{
  "summary": "2-3 sentences: what the news says about this commodity now",
  "drivers": {{ "<driver key>": {{"change": number, "reason": "one sentence", "headline_ids": [ids]}} }},
  "other": {{"change": number, "reason": "one sentence", "headline_ids": [ids]}},
  "published_forecasts": [{{"source": "bank or analyst as written", "price": number, "unit": "as written",
                             "horizon": "e.g. end-2027", "headline_id": id}}],
  "confidence": "low | medium | high"
}}
Only include published_forecasts that appear explicitly in a headline. Use the driver keys exactly: {keys}."""


def _driver_lines(info: dict) -> str:
    out = []
    for d in info["drivers"]:
        if d["change_kind"] == "pct":
            unit = "fraction (0.05 = +5%)"
        elif d["driver"] == "vix":
            unit = "index points (e.g. +5)"
        else:
            unit = "percentage points (e.g. -0.5)"
        cur = f"latest {d['value']:.4g}" if d["value"] < 1e6 else "latest (USD value)"
        out.append(f"- {d['driver']}: {d['label']} — {cur}; change in {unit}")
    return "\n".join(out)


def _clip(key: str, v) -> float:
    try:
        v = float(v)
    except (TypeError, ValueError):
        return 0.0
    lo, hi = RANGES.get(key, (-0.3, 0.3))
    return max(lo, min(hi, v))


def validate(raw: dict, info: dict, headlines: list[dict], spot: float) -> dict:
    """Keep only known drivers, clip to slider ranges, drop citations to unknown headlines."""
    ids = {h["id"] for h in headlines}
    keys = [d["driver"] for d in info["drivers"]]

    def clean(item, key):
        item = item if isinstance(item, dict) else {}
        cites = [i for i in item.get("headline_ids") or [] if isinstance(i, int) and i in ids]
        change = _clip(key, item.get("change"))
        if change and not cites:            # no evidence -> no move
            change = 0.0
        return {"change": change, "reason": str(item.get("reason") or "")[:300], "headline_ids": cites}

    drv = {k: clean((raw.get("drivers") or {}).get(k), k) for k in keys}
    other = clean(raw.get("other"), "other")
    forecasts = []
    for f in raw.get("published_forecasts") or []:
        try:
            p = float(f.get("price"))
        except (TypeError, ValueError):
            continue
        if f.get("headline_id") in ids and 0.3 * spot <= p <= 3 * spot:
            forecasts.append({"source": str(f.get("source", ""))[:80], "price": p,
                              "unit": str(f.get("unit", ""))[:30], "horizon": str(f.get("horizon", ""))[:40],
                              "headline_id": f["headline_id"]})
    conf = raw.get("confidence") if raw.get("confidence") in ("low", "medium", "high") else "low"
    return {"summary": str(raw.get("summary") or "")[:800], "drivers": drv, "other": other,
            "published_forecasts": forecasts, "confidence": conf}


def run(key: str, force: bool = False) -> dict:
    fc_path = PROCESSED_DIR / "commodities" / f"{key}.json"
    if key not in drivers.COMMODITY_DRIVERS or not fc_path.exists():
        raise ValueError("AI scenarios are available for copper and gold")
    CACHE.mkdir(parents=True, exist_ok=True)
    cache = CACHE / f"{key}_{date.today().isoformat()}.json"
    if cache.exists() and not force:
        return json.loads(cache.read_text())
    if not llm.is_configured():
        raise RuntimeError("LLM not configured — set DEEPSEEK_API_KEY")

    fc = json.loads(fc_path.read_text())
    info = fc.get("drivers") or {}
    if not info.get("drivers"):
        raise RuntimeError("Driver data not ready yet — refresh data first")
    heads = news.fetch(key)
    if not heads:
        raise RuntimeError("No news could be fetched right now")
    result = ai_view(key, info, fc["spot"], fc["label"], fc["unit"],
                     (fc.get("deck") or {}).get("long_run"), heads, date.today())
    cache.write_text(json.dumps(result))
    return result


def ai_view(key, info, spot, label, unit, long_run, heads, today: date, past: bool = False,
            extra_context: str = "") -> dict:
    """One AI scenario from a set of headlines and the driver data as of `today`."""
    model12 = (info.get("forecast") or {}).get("horizons", {}).get("12")
    model_view = f"{math.exp(model12) - 1:+.0%}" if model12 is not None else "no view"
    prompt = PROMPT.format(
        label=label, spot=spot, unit=unit, long_run=f"{long_run or 0:.4g}", today=today.isoformat(),
        driver_lines=_driver_lines(info), model_view=model_view,
        headlines="\n".join(f"{h['id']} | {h['date']} | {h['source']} | {h['title']}" for h in heads),
        keys=", ".join(d["driver"] for d in info["drivers"]),
    )
    if extra_context:
        prompt = prompt.replace("The price model uses these drivers.",
                                extra_context + "\n\nThe price model uses these drivers.", 1)
    system = SYSTEM + (PAST_RULE.format(today=today.isoformat()) if past else "")
    try:
        raw = llm.chat([{"role": "system", "content": system}, {"role": "user", "content": prompt}],
                       model=LLM_MODEL_SMART)
    except llm.LLMError as e:
        raise RuntimeError(str(e))
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        raise RuntimeError("The AI returned an unreadable answer; try again")
    result = validate(parsed, info, heads, spot)
    betas = info["attribution"].get("betas_12m") or info["attribution"]["betas"]
    changes = {k: v["change"] for k, v in result["drivers"].items()}
    macro_price = drivers.scenario_price(spot, betas, changes)
    result.update({
        "commodity": key, "spot": spot, "as_of": today.isoformat(),
        "macro_price": macro_price,
        "price": macro_price * (1 + result["other"]["change"]),
        "generated": datetime.now(timezone.utc).isoformat(),
        "model": LLM_MODEL_SMART,
        "headlines": heads,
    })
    result["change"] = result["price"] / spot - 1
    return result
