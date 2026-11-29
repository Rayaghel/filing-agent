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


def refresh_company(ticker: str, forecasts: dict, use_llm: bool) -> dict | None:
    prev = _load_existing(ticker)
    try:
        a = analyze(ticker, forecasts)
        try:
            a["filings"] = llm.recent_filings(a["cik"])
            latest = llm.latest_periodic_filing(a["cik"])
        except Exception:
            a["filings"], latest = [], None
        a["latest_filing"] = latest
        prev_acc = (prev or {}).get("latest_filing", {}) or {}
        a["new_filing"] = bool(latest and prev_acc.get("accession") and latest["accession"] != prev_acc.get("accession"))
        if use_llm and llm.is_configured():
            try:
                a["llm"] = llm.summarize_latest_filing(ticker, a["cik"], a["name"])
            except Exception as e:
                a["llm"] = {"error": str(e)}
        elif prev and prev.get("llm") and latest and prev["llm"].get("filing", {}).get("accession") == latest["accession"]:
            a["llm"] = prev["llm"]
        a["updated"] = datetime.now(timezone.utc).isoformat()
        _write(COMPANY_DIR / f"{ticker}.json", a)
        print(f"  company {ticker:5} ok")
        return a
    except Exception as e:
        print(f"  company {ticker:5} FAILED: {e}")
        traceback.print_exc(limit=1)
        return prev


def build_screener(analyses: list[dict]) -> list[dict]:
    scores = {s["ticker"]: s for s in score_universe(analyses)}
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
            "opportunity": s.get("opportunity", False),
            "flags": a["flags"], "new_filing": a.get("new_filing", False),
            "latest_filing": a.get("latest_filing"),
            "has_llm": bool(a.get("llm") and not a["llm"].get("error")),
        })
    rows.sort(key=lambda r: (r["score"] is None, -(r["score"] or 0)))
    return rows


def run(tickers=None, use_llm=False):
    t0 = time.time()
    print("Refreshing commodities + forecasts…")
    forecasts = refresh_commodities()
    print("Refreshing companies…")
    tickers = tickers or [c["ticker"] for c in company_list()]
    with ThreadPoolExecutor(max_workers=4) as ex:
        results = list(ex.map(lambda t: refresh_company(t, forecasts, use_llm), tickers))
    # screener always covers every company we have on disk
    analyses = [json.loads(p.read_text()) for p in sorted(COMPANY_DIR.glob("*.json"))]
    from src.fundamentals import SCORE_COMPONENTS
    _write(PROCESSED_DIR / "screener.json", {
        "updated": datetime.now(timezone.utc).isoformat(),
        "weights": {k: w for k, (w, _) in SCORE_COMPONENTS.items()},
        "rows": build_screener(analyses),
    })
    print(f"Done: {sum(r is not None for r in results)}/{len(tickers)} companies in {time.time() - t0:.0f}s")


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    run([a.upper() for a in args] or None, use_llm="--llm" in sys.argv)
