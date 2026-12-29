"""Copper supply & demand data from free sources.

  - LME copper warehouse stocks, daily since 2008 (Westmetall's public tables)
  - SHFE (Shanghai) copper warehouse stocks, weekly 2015 -> Oct 2025 (SHFE weekly files)
  - ICSG monthly press releases: world refined copper surplus/deficit, mine and
    refined production growth, usage growth, total exchange stocks (LME+COMEX+SHFE)

Exchange stocks are the market's visible inventory: falling stocks usually mean a
tight market (supportive for prices), rising stocks a loose one. ICSG's balance is
the official surplus/deficit estimate consultants and banks start from.
"""
import json
import re
import time
from datetime import date, timedelta
from pathlib import Path

import requests

from src import http
from src.config import PROCESSED_DIR

DIR = PROCESSED_DIR / "supply"
SEED = Path(__file__).resolve().parent.parent / "seed" / "supply"   # history shipped with the code


def _seed() -> None:
    """On a fresh server, start from the shipped history instead of re-scanning ICSG / SHFE."""
    import shutil
    DIR.mkdir(parents=True, exist_ok=True)
    for name in ("icsg_ids.json", "icsg.json", "shfe_copper.json"):
        if not (DIR / name).exists() and (SEED / name).exists():
            shutil.copy(SEED / name, DIR / name)
UA = {"User-Agent": "filing-agent/0.1 (copper market research)"}
MONTHS = {m: i for i, m in enumerate(["january", "february", "march", "april", "may", "june", "july", "august",
                                      "september", "october", "november", "december"], 1)}


# ---------------------------------------------------------------- LME (Westmetall)

def lme_stocks(start_year: int = 2008) -> dict:
    """Daily LME copper stocks (tonnes): {"dates": [...], "values": [...]}."""
    out = {}
    this_year = date.today().year
    for y in range(start_year, this_year + 1):
        url = "https://www.westmetall.com/en/markdaten.php?action=table&field=LME_Cu_stock" + \
              ("" if y == this_year else f"&year={y}")
        try:
            html = http.get(url, as_json=False, max_age_hours=12 if y == this_year else 24 * 365)
        except Exception:
            continue
        for row in re.findall(r"<tr[^>]*>(.*?)</tr>", html, re.S):
            cells = [re.sub(r"<[^>]+>", "", c).strip() for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", row, re.S)]
            if len(cells) < 2:
                continue
            m = re.match(r"(\d{1,2})\.\s*([A-Za-z]+)\s+(\d{4})", cells[0])
            if not m or m.group(2).lower() not in MONTHS:
                continue
            try:
                d = date(int(m.group(3)), MONTHS[m.group(2).lower()], int(m.group(1)))
                out[d.isoformat()] = float(cells[1].replace(",", ""))
            except ValueError:
                continue
    ds = sorted(out)
    return {"dates": ds, "values": [out[d] for d in ds], "unit": "t", "source": "LME via westmetall.com"}


# ---------------------------------------------------------------- SHFE

SHFE_URL = "https://www.shfe.com.cn/data/tradedata/future/weeklydata/{d}weeklystock.dat"


def shfe_stocks(start: date = date(2015, 1, 2), fetch: bool = True) -> dict:
    """Weekly SHFE copper warehouse stocks (tonnes, all warehouses). Available 2015 -> Oct 2025;
    SHFE moved its files after that, so recent weeks are missing for now."""
    cache = DIR / "shfe_copper.json"
    DIR.mkdir(parents=True, exist_ok=True)
    have = json.loads(cache.read_text()) if cache.exists() else {}
    misses = set(have.pop("_missing", []))
    if not fetch:
        ds = sorted(have)
        return {"dates": ds, "values": [have[x] for x in ds], "unit": "t", "source": "SHFE weekly stocks report"}
    d = start
    while d.weekday() != 4:            # Fridays
        d += timedelta(days=1)
    today = date.today()
    fetched = 0
    while d <= today:
        key = d.isoformat()
        if key not in have and key not in misses:
            try:
                r = requests.get(SHFE_URL.format(d=d.strftime("%Y%m%d")), headers=UA, timeout=30)
                if r.status_code == 200 and r.text.lstrip().startswith("{"):
                    rows = r.json().get("o_cursor", [])
                    # newer files carry VARID 'cu'; older ones only the name '铜$$COPPER'
                    tot = [x for x in rows if (str(x.get("VARID", "")).strip() == "cu"
                                               or str(x.get("VARNAME", "")).strip() == "铜$$COPPER")
                           and str(x.get("WHABBRNAME", "")).endswith("$$Total")]
                    if tot:
                        have[key] = float(tot[0]["SPOTWGHTS"])
                else:
                    misses.add(key)
                fetched += 1
                time.sleep(0.3)
            except Exception:
                pass
        d += timedelta(days=7)
    # weeks that failed within the last 60 days are retried next time
    recent = (today - timedelta(days=60)).isoformat()
    cache.write_text(json.dumps({**have, "_missing": sorted(m for m in misses if m < recent)}))
    ds = sorted(have)
    return {"dates": ds, "values": [have[x] for x in ds], "unit": "t", "source": "SHFE weekly stocks report"}


# ---------------------------------------------------------------- ICSG monthly press releases

ICSG_IDS = DIR / "icsg_ids.json"        # id -> filename, from a one-time polite scan of icsg.org downloads
ICSG_OUT = DIR / "icsg.json"
ICSG_PDF = DIR / "icsg_pdf"

ICSG_PROMPT = """This is an ICSG (International Copper Study Group) monthly press release.
Extract these numbers exactly as stated in the text. Use null when a value is not stated.
Return JSON:
{{"data_month": "YYYY-MM of the latest month the data covers (e.g. 'Preliminary data for September 2026' -> 2026-09)",
  "ytd_months": number of months in the year-to-date period (e.g. 'first nine months' -> 9; a single month -> 1),
  "ytd_balance_kt": world refined copper balance for the year-to-date period in thousand tonnes (surplus positive, deficit negative),
  "prev_year_ytd_balance_kt": the same period of the previous year, thousand tonnes (surplus positive),
  "ytd_balance_bonded_adjusted_kt": balance adjusted for Chinese bonded stock changes, thousand tonnes (surplus positive),
  "month_balance_kt": the balance for the single latest month if stated, thousand tonnes (surplus positive),
  "mine_production_yoy_pct": year-to-date change in world mine production, percent,
  "refined_production_yoy_pct": year-to-date change in world refined production, percent,
  "usage_yoy_pct": year-to-date change in world refined usage, percent,
  "china_usage_yoy_pct": year-to-date change in Chinese apparent usage, percent,
  "exchange_stocks_t": total copper stocks at the exchanges (LME, COMEX, SHFE) in tonnes,
  "evidence": "the exact sentence stating the balance"}}

TEXT:
{text}"""


def _num_in_text(v, text: str) -> bool:
    """A number counts as verified if it appears in the text (thousands may be written as '222,000 t')."""
    if v is None:
        return True
    flat = text.replace(",", "")
    a = abs(float(v))
    cands = {f"{a:g}", f"{a:.1f}", f"{int(round(a))}", f"{int(round(a * 1000))}"}
    return any(c in flat for c in cands)


def icsg_releases() -> list[dict]:
    if not ICSG_IDS.exists():
        return []
    ids = json.loads(ICSG_IDS.read_text())
    out = []
    for k, name in ids.items():
        if not name or not re.search(r"(?i)monthly[\s_\-]*press[\s_\-]*release", name):
            continue
        m = re.search(r"(\d{4})[\s._\-](\d{2})[\s._\-](\d{2})", name)
        if m:
            out.append({"id": int(k), "name": name, "released": f"{m.group(1)}-{m.group(2)}-{m.group(3)}"})
    return sorted(out, key=lambda r: r["released"])


def _icsg_text(rec: dict) -> str:
    import pdfplumber
    ICSG_PDF.mkdir(parents=True, exist_ok=True)
    path = ICSG_PDF / f"{rec['id']}.pdf"
    if not path.exists():
        r = requests.get(f"https://icsg.org/?wpdmdl={rec['id']}", headers=UA, timeout=60)
        r.raise_for_status()
        path.write_bytes(r.content)
        time.sleep(1.0)
    with pdfplumber.open(path) as pdf:
        return "\n".join((p.extract_text() or "") for p in pdf.pages[:2])


def icsg_update(since: str = "2015-01-01", use_llm: bool = True) -> list[dict]:
    """Extract every monthly release not processed yet (once each). Returns all records."""
    from src import llm
    from src.config import LLM_MODEL_FAST
    have = {r["id"]: r for r in (json.loads(ICSG_OUT.read_text()) if ICSG_OUT.exists() else [])}
    todo = [r for r in icsg_releases() if r["released"] >= since and r["id"] not in have]
    if todo and use_llm and llm.is_configured():
        from concurrent.futures import ThreadPoolExecutor

        def work(rec):
            try:
                text = _icsg_text(rec)
                raw = llm.chat([{"role": "system", "content": "Extract numbers exactly. Output JSON only."},
                                {"role": "user", "content": ICSG_PROMPT.format(text=text[:12000])}],
                               model=LLM_MODEL_FAST)
                x = json.loads(raw)
                fields = ["ytd_balance_kt", "prev_year_ytd_balance_kt", "ytd_balance_bonded_adjusted_kt",
                          "month_balance_kt", "mine_production_yoy_pct", "refined_production_yoy_pct",
                          "usage_yoy_pct", "china_usage_yoy_pct", "exchange_stocks_t"]
                clean = {}
                for f in fields:
                    v = x.get(f)
                    try:
                        v = None if v is None else float(v)
                    except (TypeError, ValueError):
                        v = None
                    clean[f] = v if _num_in_text(v, text) else None   # drop numbers not found in the text
                return {**rec, **clean, "data_month": str(x.get("data_month") or "")[:7],
                        "ytd_months": x.get("ytd_months"), "evidence": str(x.get("evidence") or "")[:400]}
            except Exception as e:
                print(f"  icsg {rec['name']}: {e}", flush=True)
                return None

        with ThreadPoolExecutor(max_workers=4) as ex:
            for r in ex.map(work, todo):
                if r:
                    have[r["id"]] = r
        DIR.mkdir(parents=True, exist_ok=True)
        ICSG_OUT.write_text(json.dumps(sorted(have.values(), key=lambda r: r["released"])))
    return sorted(have.values(), key=lambda r: r["released"])


def icsg_unread(recs: list[dict]) -> list[dict]:
    """Published releases newer than the latest one we managed to read (oldest first)."""
    latest = max((r["released"] for r in recs), default="")
    return [{"released": r["released"], "url": f"https://icsg.org/?wpdmdl={r['id']}"}
            for r in icsg_releases() if r["released"] > latest]


# ---------------------------------------------------------------- monthly panel

def _month_end(series: dict) -> dict[str, float]:
    """Last observation in each calendar month."""
    out = {}
    for d, v in zip(series["dates"], series["values"]):
        out[d[:7]] = v
    return out


def copper_monthly() -> dict:
    """Month -> visible exchange stocks and ICSG balance figures.

    stocks: LME + SHFE month-end (tonnes); SHFE is missing after Oct 2025, so from then
    the combined series uses LME plus the last SHFE level (flagged).
    icsg_*: as published for that data month (released ~2 months later).
    """
    _seed()
    lme = _month_end(lme_stocks())
    shfe = _month_end(shfe_stocks(fetch=False)) if (DIR / "shfe_copper.json").exists() else {}
    months = sorted(lme)
    last_shfe = None
    rows = {}
    for m in months:
        s = shfe.get(m)
        filled = False
        if s is None and last_shfe is not None and m > max(shfe):
            s, filled = last_shfe, True
        if s is not None:
            last_shfe = s if not filled else last_shfe
        rows[m] = {"lme": lme[m], "shfe": s, "visible": lme[m] + (s or 0) if s is not None else None,
                   "shfe_estimated": filled}
    icsg = json.loads(ICSG_OUT.read_text()) if ICSG_OUT.exists() else []
    by_month = {}
    for r in icsg:                       # later releases revise earlier months; keep the latest
        if r.get("data_month") and r.get("ytd_balance_kt") is not None:
            by_month[r["data_month"]] = r
    prev = None
    for m in sorted(by_month):
        r = by_month[m]
        month_bal = r.get("month_balance_kt")
        if month_bal is None and prev and prev["data_month"][:4] == m[:4] and r.get("ytd_months") and \
                prev.get("ytd_months") and r["ytd_months"] == prev["ytd_months"] + 1:
            month_bal = r["ytd_balance_kt"] - prev["ytd_balance_kt"]
        if r.get("ytd_months") == 1:
            month_bal = r["ytd_balance_kt"]
        rows.setdefault(m, {}).update({
            "icsg_ytd_balance_kt": r["ytd_balance_kt"], "icsg_month_balance_kt": month_bal,
            "icsg_released": r["released"], "icsg_mine_yoy": r.get("mine_production_yoy_pct"),
            "icsg_usage_yoy": r.get("usage_yoy_pct"), "icsg_refined_yoy": r.get("refined_production_yoy_pct"),
            "icsg_exchange_stocks_t": r.get("exchange_stocks_t")})
        prev = r
    return dict(sorted(rows.items()))


def icsg_discover_new(ahead: int = 80) -> int:
    """Look for new ICSG uploads just above the highest known file ID (polite: ~1 request/second)."""
    import urllib.parse
    ids = json.loads(ICSG_IDS.read_text()) if ICSG_IDS.exists() else {}
    top = max((int(k) for k, v in ids.items() if v), default=9434)
    found = 0
    for i in range(top + 1, top + ahead + 1):
        if str(i) in ids and ids[str(i)]:
            continue
        try:
            r = requests.head(f"https://icsg.org/?wpdmdl={i}", headers=UA, allow_redirects=True, timeout=20)
            m = re.search(r'filename="([^"]+)"', r.headers.get("content-disposition", ""))
            name = urllib.parse.unquote(m.group(1)) if m and r.headers.get("content-type", "").startswith("application/pdf") else ""
            if name:
                ids[str(i)] = name
                found += 1
        except Exception:
            pass
        time.sleep(1.0)
    DIR.mkdir(parents=True, exist_ok=True)
    ICSG_IDS.write_text(json.dumps(ids))
    return found


def refresh(use_llm: bool = True) -> dict:
    """Daily: update stocks; look for and read new ICSG releases; write the copper supply summary."""
    _seed()
    lme = lme_stocks()
    shfe = shfe_stocks()
    try:
        icsg_discover_new()
    except Exception as e:
        print(f"  icsg discover failed: {e}")
    recs = icsg_update(use_llm=use_llm)
    panel = copper_monthly()
    summary = {
        "updated": date.today().isoformat(),
        "lme": {"dates": lme["dates"], "values": lme["values"]},
        "shfe": {"dates": shfe["dates"], "values": shfe["values"]},
        "icsg": [{k: r.get(k) for k in ("released", "data_month", "ytd_months", "ytd_balance_kt",
                                        "prev_year_ytd_balance_kt", "ytd_balance_bonded_adjusted_kt",
                                        "month_balance_kt", "mine_production_yoy_pct", "refined_production_yoy_pct",
                                        "usage_yoy_pct", "china_usage_yoy_pct", "exchange_stocks_t", "evidence")}
                 | {"url": f"https://icsg.org/?wpdmdl={r['id']}"} for r in recs[-24:]],
        "icsg_unread": icsg_unread(recs),
        "notes": [
            "LME stocks: daily via westmetall.com. Shanghai (SHFE): weekly, available to Nov 2025 "
            "(the exchange moved its files after that).",
            "ICSG data is published about two months after the month it describes.",
            "Tested 2015-2026: none of these signals predicted copper's next 3, 6 or 12 months with statistical "
            "confidence. They help explain moves (adding LME stocks raised the share of monthly moves explained "
            "from 23% to 30%) rather than forecast them.",
        ],
    }
    (DIR / "copper_summary.json").write_text(json.dumps(summary))
    return {"lme_days": len(lme["dates"]), "shfe_weeks": len(shfe["dates"]), "icsg_releases": len(recs),
            "panel_months": len(panel)}


if __name__ == "__main__":
    import sys
    print(refresh(use_llm="--no-llm" not in sys.argv))
