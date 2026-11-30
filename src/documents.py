"""Company report library: download filings once, keep them, search them, and
extract an operations timeline with the LLM (once per document).

What is kept per company (last ~12 months, max ~16 documents):
  - quarterly/annual reports: 10-Q, 10-K, 20-F, 40-F (MD&A and statements)
  - event filings: 8-K (results, operational updates) and 6-K (foreign filers'
    press releases, production updates, MD&A) — their exhibits, not the cover

Documents never change once filed, so each one is fetched and digested exactly
once. Search is BM25 over ~1,500-character passages (no external service).
"""
import json
import math
import re
from collections import Counter
from datetime import date, timedelta

import requests

from src import edgar, llm
from src.config import LLM_MODEL_FAST, PROCESSED_DIR, SEC_USER_AGENT

DOCS = PROCESSED_DIR / "docs"
PERIODIC = ("10-K", "10-Q", "20-F", "40-F")
EVENT_ITEMS_8K = ("2.02", "7.01", "8.01")       # results, Reg FD, other events
MAX_PERIODIC, MAX_EVENTS, MONTHS = 4, 12, 12
CHUNK = 1500

OPS_WORDS = ("production", "operation", "outage", "shutdown", "shut down", "suspend", "maintenance", "repair",
             "weather", "storm", "snow", "rain", "flood", "drought", "fire", "earthquake", "strike", "labour",
             "labor", "blockade", "permit", "accident", "fatal", "incident", "mill", "smelter", "concentrator",
             "guidance", "outlook", "expansion", "ramp", "commission", "closure", "care and maintenance",
             "throughput", "grade", "recovery", "downtime", "power", "water", "tailings")

DIGEST_SYSTEM = """You read mining company filings and extract operational events precisely.
Only report what the text says; quote it exactly. Output valid JSON only."""

DIGEST_PROMPT = """Company: {name} ({ticker}) — {form} filed {filed}

From the text below, list every event that affected or will affect OPERATIONS or PRODUCTION:
weather (snow, storms, floods, drought, fires), equipment failures, outages, planned
maintenance or repairs, shutdowns/suspensions, strikes or blockades, accidents, permits,
power/water problems, ramp-ups, expansions, closures, grade or recovery changes.

Return JSON:
{{
  "period": "reporting period the document covers, as written, or null",
  "events": [{{
    "event": "short description",
    "type": "weather|maintenance|outage|labour|accident|permit|expansion|closure|grade|power_water|other",
    "timing": "past|ongoing|upcoming",
    "when": "date or period as written, or null",
    "site": "mine/operation name, or null",
    "impact": "effect on production/costs as written (numbers if given), or null",
    "quote": "exact sentence from the text (<= 300 characters)"
  }}],
  "guidance_changes": ["any change to production/cost/capex guidance, quoted"]
}}
Return an empty list if nothing qualifies. Never invent events.

TEXT:
{text}"""


# ---------------------------------------------------------------- fetching

def _get(url: str) -> str:
    """Fetch without the shared HTTP cache (documents are stored here instead)."""
    import time
    time.sleep(0.12)                    # SEC: max 10 requests/second
    r = requests.get(url, headers={"User-Agent": SEC_USER_AGENT}, timeout=60)
    r.raise_for_status()
    return r.text


def _exhibits(cik: str, accession: str, primary: str, form: str) -> list[str]:
    """Which files of a filing to keep: the report itself for periodic forms; the
    substantive exhibits (press release, MD&A) for 8-K/6-K."""
    if form in ("10-K", "10-Q"):
        return [primary]
    idx = json.loads(_get(f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{accession.replace('-', '')}/index.json"))
    docs = [d for d in idx["directory"]["item"]
            if d["name"].lower().endswith((".htm", ".html")) and not re.match(r"R\d+\.htm", d["name"])
            and "index" not in d["name"].lower() and d["name"] != primary and int(d.get("size") or 0) > 4000]
    docs.sort(key=lambda d: -int(d["size"]))
    if form in ("20-F", "40-F"):
        return ([primary] if primary else []) + [d["name"] for d in docs[:2]]
    return [d["name"] for d in docs[:2]] or [primary]


def select_filings(cik: str) -> list[dict]:
    sub = edgar.get_submissions(cik)
    r = sub["filings"]["recent"]
    cutoff = (date.today() - timedelta(days=31 * MONTHS)).isoformat()
    periodic, events = [], []
    for i, form in enumerate(r["form"]):
        filed = r["filingDate"][i]
        if filed < cutoff and len(periodic) >= 2:
            break
        rec = {"form": form, "filed": filed, "accession": r["accessionNumber"][i],
               "primary": r["primaryDocument"][i], "report_date": r["reportDate"][i],
               "items": (r.get("items") or [""] * len(r["form"]))[i]}
        if form in PERIODIC and len(periodic) < MAX_PERIODIC:
            periodic.append(rec)
        elif filed >= cutoff and len(events) < MAX_EVENTS and (
                form == "6-K" or (form == "8-K" and any(it in (rec["items"] or "") for it in EVENT_ITEMS_8K))):
            events.append(rec)
    return periodic + events


# ---------------------------------------------------------------- text & chunks

HEADING = re.compile(r"^[A-Z0-9][^.!?]{2,90}$")


def chunk_text(text: str) -> list[dict]:
    """~1,500-character passages, each tagged with the nearest heading above it."""
    paras = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    chunks, buf, heading = [], "", ""
    for p in paras:
        if len(p) < 100 and HEADING.match(p) and not p.replace(" ", "").isdigit():
            if buf:
                chunks.append({"heading": heading, "text": buf.strip()})
                buf = ""
            heading = p
            continue
        if len(buf) + len(p) > CHUNK and buf:
            chunks.append({"heading": heading, "text": buf.strip()})
            buf = ""
        buf += p + "\n\n"
    if buf.strip():
        chunks.append({"heading": heading, "text": buf.strip()})
    return [c for c in chunks if len(c["text"]) > 30]   # drop only fragments (page numbers, labels)


BOILER = re.compile(r"(?i)securities|exchange act|commission|washington|pursuant|form \d|report of foreign|"
                    r"exhibit|filed by|check mark|registrant|☒|☐|^\d+$|^page|table of contents|newsfile")
NEWSY = re.compile(r"(?i)announc|reports?\b|results|production|update|completes|provides|declares|quarter|guidance")


def _title(text: str, f: dict) -> str:
    if f["form"] in ("10-Q", "10-K", "20-F", "40-F"):
        kind = {"10-Q": "Quarterly report", "10-K": "Annual report", "20-F": "Annual report",
                "40-F": "Annual report"}[f["form"]]
        return f"{kind} for period ended {f.get('report_date') or f['filed']}"
    lines = [ln.strip() for ln in text.splitlines()[:120] if 20 < len(ln.strip()) < 180 and not BOILER.search(ln)]
    for ln in lines:
        if NEWSY.search(ln):
            return ln
    return lines[0] if lines else f["form"]


# ---------------------------------------------------------------- digest (LLM, once)

def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


def digest(doc: dict, name: str, ticker: str) -> dict:
    """Operations events from one document, quotes verified against its text."""
    full = "\n\n".join(c["text"] for c in doc["chunks"])
    # Long reports: send the passages densest in operations words (kept in document order).
    scored = []
    for i, c in enumerate(doc["chunks"]):
        low = c["text"].lower()
        hits = sum(low.count(w) for w in OPS_WORDS)
        if hits:
            scored.append((hits / (len(low) ** 0.5), i))
    keep, size = set(), 0
    for _, i in sorted(scored, reverse=True):
        if size > 60_000:
            break
        keep.add(i)
        size += len(doc["chunks"][i]["text"])
    text = "\n\n".join(doc["chunks"][i]["text"] for i in sorted(keep)) or full[:60_000]
    raw = llm.chat([{"role": "system", "content": DIGEST_SYSTEM},
                    {"role": "user", "content": DIGEST_PROMPT.format(name=name, ticker=ticker, form=doc["form"],
                                                                     filed=doc["filed"], text=text)}],
                   model=LLM_MODEL_FAST)
    try:
        out = json.loads(raw)
    except json.JSONDecodeError:
        return {"events": [], "guidance_changes": [], "error": "unreadable answer"}
    haystack = _norm(full)
    events = []
    for e in out.get("events") or []:
        if not isinstance(e, dict) or not e.get("event"):
            continue
        q = str(e.get("quote") or "")
        e["quote_verified"] = bool(q) and _norm(q)[:120] in haystack
        if e["timing"] not in ("past", "ongoing", "upcoming"):
            e["timing"] = "past"
        events.append({k: e.get(k) for k in ("event", "type", "timing", "when", "site", "impact", "quote",
                                             "quote_verified")})
    return {"period": out.get("period"), "events": events,
            "guidance_changes": [str(g)[:400] for g in out.get("guidance_changes") or []][:8]}


# ---------------------------------------------------------------- store

def _dir(ticker: str):
    d = DOCS / ticker.upper()
    d.mkdir(parents=True, exist_ok=True)
    return d


def manifest(ticker: str) -> list[dict]:
    p = _dir(ticker) / "manifest.json"
    return json.loads(p.read_text()) if p.exists() else []


def load(ticker: str, accession: str) -> dict | None:
    p = _dir(ticker) / f"{accession}.json"
    return json.loads(p.read_text()) if p.exists() else None


def ingest(ticker: str, name: str, cik: str, use_llm: bool = True, max_new: int = 20) -> dict:
    """Fetch any filings not stored yet; digest any not digested yet. Incremental."""
    d = _dir(ticker)
    have = {m["accession"]: m for m in manifest(ticker)}
    wanted = select_filings(cik)
    added = digested = 0
    for f in wanted:
        if f["accession"] in have or added >= max_new:
            continue
        try:
            files = _exhibits(cik, f["accession"], f["primary"], f["form"])
            texts = []
            for name_ in files:
                html = _get(edgar.filing_url(cik, f["accession"], name_))
                texts.append(llm.html_to_text(html))
            text = "\n\n".join(texts)
        except Exception as e:
            print(f"    {ticker} {f['form']} {f['filed']}: fetch failed ({e})")
            continue
        chunks = chunk_text(text)
        if not chunks:
            continue
        doc = {**f, "files": files, "url": edgar.filing_url(cik, f["accession"], files[0]),
               "title": _title(text, f), "chars": len(text), "chunks": chunks, "digest": None}
        (d / f"{f['accession']}.json").write_text(json.dumps(doc))
        have[f["accession"]] = {k: doc[k] for k in ("accession", "form", "filed", "report_date", "items", "url",
                                                    "title", "chars")} | {"n_chunks": len(chunks), "digested": False}
        added += 1
    # digest anything not digested yet (once per document)
    if use_llm and llm.is_configured():
        from concurrent.futures import ThreadPoolExecutor

        def work(acc):
            doc = load(ticker, acc)
            if not doc:
                return acc, None
            try:
                doc["digest"] = digest(doc, name, ticker)
                (d / f"{acc}.json").write_text(json.dumps(doc))
                return acc, len(doc["digest"]["events"])
            except Exception as e:
                print(f"    {ticker} digest {have[acc]['form']} {have[acc]['filed']} failed: {e}")
                return acc, None

        todo = [a for a, m in have.items() if not m.get("digested")]
        with ThreadPoolExecutor(max_workers=4) as ex:
            for acc, n in ex.map(work, todo):
                if n is not None:
                    have[acc]["digested"] = True
                    have[acc]["n_events"] = n
                    digested += 1
    # keep only what is still wanted (rolling 12-month window) + write manifest
    keep = {f["accession"] for f in wanted} | {a for a, m in have.items() if m["form"] in PERIODIC}
    entries = sorted((m for a, m in have.items() if a in keep), key=lambda m: m["filed"], reverse=True)
    (d / "manifest.json").write_text(json.dumps(entries))
    return {"added": added, "digested": digested, "documents": len(entries)}


def timeline(ticker: str) -> list[dict]:
    """All operations events across stored documents, newest filing first."""
    out = []
    for m in manifest(ticker):
        doc = load(ticker, m["accession"])
        for e in ((doc or {}).get("digest") or {}).get("events", []):
            out.append({**e, "form": m["form"], "filed": m["filed"], "url": m["url"], "accession": m["accession"]})
    # the same event often appears in a press release and the MD&A filed the same day
    seen, unique = set(), []
    for e in sorted(out, key=lambda e: e["filed"], reverse=True):
        k = (e["filed"], e.get("type"), _norm(e["event"])[:40])
        kq = _norm(e.get("quote") or "")[:80]
        if k in seen or (kq and kq in seen):
            continue
        seen.update({k, kq} if kq else {k})
        unique.append(e)
    out = unique
    order = {"upcoming": 0, "ongoing": 1, "past": 2}
    out.sort(key=lambda e: e["filed"], reverse=True)              # newest filing first...
    return sorted(out, key=lambda e: order.get(e["timing"], 3))   # ...within upcoming / ongoing / past


# ---------------------------------------------------------------- search (BM25)

STOP = set("the a an and or of to in on for by with at from as is are was were be been this that these those it its "
           "our we their they which will would may can could has have had not no than then also such into over".split())
_INDEX: dict = {}


def _tokens(s: str) -> list[str]:
    return [t for t in re.findall(r"[a-z0-9]+", s.lower()) if len(t) > 1 and t not in STOP]


def _index(ticker: str):
    key = (ticker, tuple(m["accession"] for m in manifest(ticker)))
    if _INDEX.get(ticker, (None,))[0] == key:
        return _INDEX[ticker][1]
    passages = []
    for m in manifest(ticker):
        doc = load(ticker, m["accession"])
        for i, c in enumerate((doc or {}).get("chunks", [])):
            passages.append({"form": m["form"], "filed": m["filed"], "url": m["url"], "title": m["title"],
                             "heading": c["heading"], "text": c["text"], "i": i,
                             "tf": Counter(_tokens(c["heading"] + " " + c["text"]))})
    df = Counter(t for p in passages for t in p["tf"])
    avg = sum(sum(p["tf"].values()) for p in passages) / max(len(passages), 1)
    idx = {"passages": passages, "df": df, "n": len(passages), "avg": avg}
    _INDEX[ticker] = (key, idx)
    return idx


def search(ticker: str, query: str, k: int = 6) -> list[dict]:
    idx = _index(ticker.upper())
    q = _tokens(query)
    if not q or not idx["n"]:
        return []
    k1, b = 1.5, 0.75
    scored = []
    for p in idx["passages"]:
        tf, length = p["tf"], sum(p["tf"].values())
        s = 0.0
        for t in q:
            if t in tf:
                idf = math.log(1 + (idx["n"] - idx["df"][t] + 0.5) / (idx["df"][t] + 0.5))
                s += idf * tf[t] * (k1 + 1) / (tf[t] + k1 * (1 - b + b * length / idx["avg"]))
        if s > 0:
            scored.append((s, p))
    scored.sort(key=lambda x: -x[0])
    return [{k_: p[k_] for k_ in ("form", "filed", "url", "title", "heading", "text")} | {"score": round(s, 2)}
            for s, p in scored[:k]]


def run_all(use_llm: bool = True) -> None:
    """Incremental ingest for every company (new filings only; digests once)."""
    from src.universe import company_list
    tm = edgar.ticker_map()
    for c in company_list():
        t = c["ticker"]
        try:
            r = ingest(t, c["name"], tm[t]["cik"], use_llm=use_llm)
            print(f"  docs {t:5} +{r['added']} new, {r['digested']} digested, {r['documents']} kept", flush=True)
        except Exception as e:
            print(f"  docs {t:5} FAILED: {e}", flush=True)


if __name__ == "__main__":
    import sys
    run_all(use_llm="--no-llm" not in sys.argv)
