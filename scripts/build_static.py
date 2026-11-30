"""Export a read-only static snapshot of the app (no server needed).

    python -m src.pipeline            # make sure data is fresh first
    python scripts/build_static.py    # writes data/static_site/

The snapshot uses the same UI (web/app.js) in static mode: it reads JSON files
instead of the API. Time travel is pre-computed for 1-60 months back.
"""
import json
from datetime import date
import re
import shutil
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src import glossary  # noqa: E402
from src.config import PROCESSED_DIR  # noqa: E402
from src.universe import COMMODITIES  # noqa: E402

OUT = ROOT / "data" / "static_site"
ECHARTS = "https://cdnjs.cloudflare.com/ajax/libs/echarts/5.5.1/echarts.min.js"
MAX_MONTHS = (date.today().year - 2019) * 12 + date.today().month - 1   # back to Jan 2019


def _tt(key):
    from src.forecast import time_travel
    return key, {str(m): time_travel(key, m) for m in range(1, MAX_MONTHS + 1)}


def link_safe_routes(js: str) -> str:
    """Shared artifact links only carry plain '#name' hashes."""
    js = js.replace("#/company/", "#company-").replace("#/commodity/", "#commodity-")
    js = js.replace('"#/learn"', '"#learn"').replace("#/learn", "#learn")
    return re.sub(r'href="#/"', 'href="#screener"', js)


def main():
    if OUT.exists():
        shutil.rmtree(OUT)
    data = OUT / "data"
    (data / "companies").mkdir(parents=True)
    (data / "commodities").mkdir()
    (data / "time-travel").mkdir()

    shutil.copy(PROCESSED_DIR / "screener.json", data / "screener.json")
    for p in (PROCESSED_DIR / "companies").glob("*.json"):
        shutil.copy(p, data / "companies" / p.name)
    summary = []
    for key, c in COMMODITIES.items():
        p = PROCESSED_DIR / "commodities" / f"{key}.json"
        if not p.exists():
            continue
        shutil.copy(p, data / "commodities" / p.name)
        d = json.loads(p.read_text())
        summary.append({"key": key, "label": c["label"], "unit": c["unit"], "spot": d["spot"],
                        "scenarios": d["scenarios"], "has_curve": bool(d["models"]["futures"]["points"]),
                        "deck": d.get("deck")})
    (data / "commodities.json").write_text(json.dumps(summary))
    if (PROCESSED_DIR / "backtest.json").exists():
        shutil.copy(PROCESSED_DIR / "backtest.json", data / "backtest.json")
    (data / "glossary.json").write_text(json.dumps(glossary.as_dict()))

    keys = [s["key"] for s in summary]
    with ProcessPoolExecutor() as ex:
        for key, tt in ex.map(_tt, keys):
            (data / "time-travel" / f"{key}.json").write_text(json.dumps(tt))
            print("time travel", key, "ok")

    css = (ROOT / "web" / "design-system.css").read_text()
    js = link_safe_routes((ROOT / "web" / "app.js").read_text())
    nav = """<a href="#screener" data-nav="screener">Screener</a>
      <a href="#commodity-copper" data-nav="commodity">Commodities</a>
      <a href="#holdings" data-nav="holdings">Holdings</a>
      <a href="#backtest" data-nav="backtest">Backtest</a>
      <a href="#learn" data-nav="learn">Learn</a>"""
    html = f"""<title>Filing Agent</title>
<meta name="claude:viewport-fit-sides" content="cover">
<style>
{css}
body::before {{ content: ""; position: fixed; inset: 0 0 auto; height: env(safe-area-inset-top, 0px); z-index: 10; background: var(--surface-1); }}
.topbar {{ padding-left: max(16px, env(safe-area-inset-left, 0px)); padding-right: max(16px, env(safe-area-inset-right, 0px)); }}
</style>
<script src="{ECHARTS}"></script>
<header class="topbar">
  <a class="brand" href="#screener"><span class="brand-mark"></span>Filing Agent</a>
  <nav class="nav" id="nav">
      {nav}
  </nav>
  <div class="spacer"></div>
  <input class="search" id="search" placeholder="Jump to ticker…" list="tickers" style="width:160px" aria-label="Jump to ticker">
  <datalist id="tickers"></datalist>
  <button class="btn" id="themeBtn" title="Toggle light/dark theme">Theme</button>
</header>
<main class="page" id="app"><div class="skeleton">Loading…</div></main>
<div class="tip" id="tip"></div>
<script>window.STATIC_DATA_BASE = "data/";</script>
<script>
{js}
</script>
"""
    (OUT / "index.html").write_text(html)
    n = sum(1 for _ in OUT.rglob("*") if _.is_file())
    size = sum(p.stat().st_size for p in OUT.rglob("*") if p.is_file())
    print(f"Wrote {OUT} ({n} files, {size / 1e6:.1f} MB)")


if __name__ == "__main__":
    main()
