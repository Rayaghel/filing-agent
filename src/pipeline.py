"""Refresh everything: commodities -> forecasts -> company analyses -> screener.

Run:  python -m src.pipeline            (all companies)
      python -m src.pipeline FCX TECK   (subset)
      python -m src.pipeline --llm      (also summarise new filings with the LLM)

Designed to run on a schedule (cron / GitHub Actions). Detects new filings by
comparing the latest accession number with the previous run.
"""
import json
import sys
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from src import llm
from src.config import PROCESSED_DIR
from src.forecast import forecast_commodity
from src.fundamentals import analyze, score_universe
from src.universe import COMMODITIES, company_list

# Bump when a code change needs the data rebuilt (new fields the UI relies on).
# The hosted app rebuilds automatically on start-up when the stored version differs.
DATA_VERSION = 6   # 6: base case only from models that beat "no change" (5: LME stocks in copper drivers; 4: drivers, scenarios, AI pick)

COMPANY_DIR = PROCESSED_DIR / "companies"
COMMODITY_DIR = PROCESSED_DIR / "commodities"


def _write(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, default=str))


def refresh_commodities(keys=None) -> dict:
    out = {}
    for key in keys or COMMODITIES:
        try:
            t = time.time()
            fc = forecast_commodity(key)
            _write(COMMODITY_DIR / f"{key}.json", fc)
            out[key] = fc
            print(f"  commodity {key:10} ok ({time.time() - t:.1f}s)")
        except Exception as e:
            print(f"  commodity {key:10} FAILED: {e}")
    return out


def _load_existing(ticker):
    p = COMPANY_DIR / f"{ticker}.json"
    return json.loads(p.read_text()) if p.exists() else None


def refresh_company(ticker: str, forecasts: dict, use_llm: bool, market_ctx: dict) -> dict | None:
    prev = _load_existing(ticker)
    try:
        from src.edgar import ticker_map
        cik = ticker_map()[ticker]["cik"]
        try:
            filings = llm.recent_filings(cik)
            latest = llm.latest_periodic_filing(cik)
        except Exception:
            filings, latest = [], None
        # Filing summary first: its production guidance feeds the forward estimate.
        summary = None
        if use_llm and llm.is_configured():
            try:
                from src.universe import get_company
                summary = llm.summarize_latest_filing(ticker, cik, (get_company(ticker) or {}).get("name", ticker))
            except Exception as e:
                summary = {"error": str(e)}
        elif prev and prev.get("llm") and latest and prev["llm"].get("filing", {}).get("accession") == latest["accession"]:
            summary = prev["llm"]
        ops = ((summary or {}).get("summary") or {}).get("production_guidance")

        a = analyze(ticker, forecasts, commodity_hist=market_ctx["hist"], cpi=market_ctx["cpi"], ops=ops)
        a["filings"] = filings
        a["latest_filing"] = latest
        prev_acc = (prev or {}).get("latest_filing", {}) or {}
        a["new_filing"] = bool(latest and prev_acc.get("accession") and latest["accession"] != prev_acc.get("accession"))
        if summary:
            a["llm"] = summary
        a["updated"] = datetime.now(timezone.utc).isoformat()
        _write(COMPANY_DIR / f"{ticker}.json", a)
        print(f"  company {ticker:5} ok")
        return a
    except Exception as e:
        print(f"  company {ticker:5} FAILED: {e}")
        traceback.print_exc(limit=1)
        return prev


def log_forecasts(forecasts: dict, use_llm: bool) -> None:
    """Write today's predictions to the forward scoreboard (plus a daily AI pick for copper/gold)."""
    from src import ai_scenario, scoreboard
    for key, fc in forecasts.items():
        ai = None
        if use_llm and llm.is_configured() and key in ("copper", "gold"):
            try:
                ai = ai_scenario.run(key)          # cached per day
            except Exception as e:
                print(f"  ai pick {key} FAILED: {e}")
        try:
            scoreboard.log(key, fc, ai)
        except Exception as e:
            print(f"  scoreboard {key} FAILED: {e}")


def market_context() -> dict:
    """Full commodity price histories + CPI (for inflation-adjusted long-run prices)."""
    from src.market import commodity_history, fred_series
    hist = {}
    for key in COMMODITIES:
        try:
            h = commodity_history(key)
            hist[key] = {"dates": h["dates"], "close": h["close"]}
        except Exception as e:
            print(f"  history {key} FAILED: {e}")
    return {"hist": hist, "cpi": fred_series("CPIAUCSL")}


def _val_cols(v: dict | None) -> dict:
    if not v:
        return {}
    m = v.get("multiples") or {}
    return {
        "norm_ev_to_ebitda": (m.get("normalised") or {}).get("ev_to_ebitda"),
        "norm_ebitda_negative": ((m.get("normalised") or {}).get("ebitda") or 0) <= 0 if m.get("normalised") else None,
        "fwd_ev_to_ebitda": (m.get("forward") or {}).get("ev_to_ebitda"),
        "norm_fcf_yield": (m.get("normalised") or {}).get("fcf_yield"),
        "cycle_premium": v.get("cycle_premium"),
        "history_percentile": v.get("history_percentile"),
        "production_change": v.get("production_change"),
    }


def build_screener(analyses: list[dict]) -> list[dict]:
    scores = {s["ticker"]: s for s in score_universe(analyses)}
    try:   # "what commodity price is in the stock" (src/implied.py)
        from src import implied
        imp = implied.compute_universe(analyses, implied._live_spots())
    except Exception as e:
        print(f"  implied prices FAILED: {e}")
        imp = {}
    try:   # unit cost, cost margin at spot, cost-curve quartile (src/mine_metrics.py)
        from src import mine_metrics
        costs = {r["ticker"]: r for r in mine_metrics.compute_universe()["rows"]}
    except Exception as e:
        print(f"  unit costs FAILED: {e}")
        costs = {}
    rows = []
    for a in analyses:
        s = scores.get(a["ticker"], {})
        rows.append({
            "ticker": a["ticker"], "name": a["name"], "country": a["country"],
            "commodities": sorted(a["mix"], key=lambda k: -a["mix"][k]),
            "currency": a["currency"],
            "price": a["market"]["price"], "market_cap_usd": a["market"]["market_cap_usd"],
            "drawdown_52w": a["market"]["drawdown_52w"],
            "revenue": a["flows"].get("revenue"), "flows_basis": a["flows_basis"],
            **{k: a["ratios"].get(k) for k in ("ebitda_margin", "fcf_margin", "net_debt_to_ebitda",
                                                "ev_to_ebitda", "pe", "fcf_yield", "roe")},
            "revenue_cagr_3y": a["growth"].get("revenue_cagr_3y"),
            "score": s.get("score"), "score_components": s.get("components"),
            "quality": s.get("quality"), "value": s.get("value"),
            "value_components": s.get("value_components"),
            "legacy_score": s.get("legacy_score"),
            "opportunity": s.get("opportunity", False),
            **_val_cols(a.get("valuation")),
            **(implied.screener_cols(imp.get(a["ticker"])) if imp else {}),
            **(mine_metrics.screener_cols(costs.get(a["ticker"])) if costs else {}),
            "flags": a["flags"], "new_filing": a.get("new_filing", False),
            "latest_filing": a.get("latest_filing"),
            "has_llm": bool(a.get("llm") and not a["llm"].get("error")),
        })
    rows.sort(key=lambda r: (r["score"] is None, -(r["score"] or 0)))
    return rows


def prune_cache(max_age_days: int = 21):
    """Delete cached HTTP responses older than max_age_days (keeps the disk small)."""
    from src.config import CACHE_DIR
    cutoff = time.time() - max_age_days * 86400
    for p in CACHE_DIR.glob("*"):
        try:
            if p.stat().st_mtime < cutoff:
                p.unlink()
        except OSError:
            pass


def run(tickers=None, use_llm=False):
    t0 = time.time()
    prune_cache()
    print("Refreshing commodities + forecasts…")
    forecasts = refresh_commodities()
    print("Refreshing companies…")
    tickers = tickers or [c["ticker"] for c in company_list()]
    ctx = market_context()
    from datetime import date
    from src.valuation import deck_for
    for key, fc in forecasts.items():   # long-run price + cycle position on each commodity page
        if key in ctx["hist"]:
            fc["deck"] = deck_for(key, ctx["hist"][key], ctx["cpi"], date.today().isoformat()[:7], fc)
            _write(COMMODITY_DIR / f"{key}.json", fc)
    log_forecasts(forecasts, use_llm)
    with ThreadPoolExecutor(max_workers=4) as ex:
        results = list(ex.map(lambda t: refresh_company(t, forecasts, use_llm, ctx), tickers))
    # screener always covers every company we have on disk
    analyses = [json.loads(p.read_text()) for p in sorted(COMPANY_DIR.glob("*.json"))]
    from src.valuation import (CYCLE_WARNING, OPPORTUNITY_QUALITY, OPPORTUNITY_VALUE,
                               QUALITY_COMPONENTS, VALUE_COMPONENTS)
    _write(PROCESSED_DIR / "screener.json", {
        "updated": datetime.now(timezone.utc).isoformat(),
        "data_version": DATA_VERSION,
        "weights": {k: w for k, (w, _) in QUALITY_COMPONENTS.items()},
        "value_weights": {k: w for k, (w, _) in VALUE_COMPONENTS.items()},
        "rules": {"quality_min": OPPORTUNITY_QUALITY, "value_min": OPPORTUNITY_VALUE,
                  "cycle_warning": CYCLE_WARNING},
        "rows": build_screener(analyses),
    })
    try:   # unit costs per filing -> costs_history.json (src/mine_metrics.py); no network, no LLM
        from src import mine_metrics
        print(f"  costs history: {mine_metrics.record_history()} new filing record(s)")
    except Exception as e:
        print(f"  costs history FAILED: {e}")
    print(f"Done: {sum(r is not None for r in results)}/{len(tickers)} companies in {time.time() - t0:.0f}s")


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    run([a.upper() for a in args] or None, use_llm="--llm" in sys.argv)
