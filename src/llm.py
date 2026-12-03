"""LLM analysis layer (DeepSeek by default, any OpenAI-compatible API works).

The LLM only *reads text and summarises it*. It never produces the numbers
shown in tables — those come from XBRL. Its job:
  - summarise what changed in the latest filing,
  - pull out management guidance, operational events (closures, expansions),
  - quote any statements about commodity price outlook, with the source.
"""
import json
import re
from html import unescape

import requests

from src import edgar, http
from src.config import LLM_API_KEY, LLM_BASE_URL, LLM_MODEL_SMART, PROCESSED_DIR

PERIODIC_FORMS = ("10-K", "10-Q", "20-F", "40-F", "6-K")
MAX_CHARS = 120_000  # ~30k tokens; keeps a filing well under $0.05 on DeepSeek

SYSTEM_PROMPT = """You are a careful mining-equity analyst. You read company filings and
report ONLY what the text says. Never invent numbers. If something is not in the
text, say "not disclosed". Quote short phrases as evidence. Output valid JSON only."""

USER_TEMPLATE = """Company: {name} ({ticker})
Filing: {form} filed {filed}

Read the filing text below and return JSON with exactly these keys:
{{
  "headline": "one-sentence summary of the period",
  "key_points": ["3-6 bullet points on results and what changed vs prior period"],
  "guidance": ["production / cost / capex guidance stated by management, with numbers as written"],
  "operational_events": ["mine closures, suspensions, expansions, strikes, accidents, M&A, permits"],
  "commodity_outlook": [{{"commodity": "...", "statement": "what management says about price/market", "quote": "short exact quote"}}],
  "risks": ["material risks highlighted in this filing"],
  "tone": "positive | neutral | cautious | negative",
  "unit_costs": ["any per-unit cost metrics stated, e.g. 'AISC $1,350/oz', 'C1 cost $1.60/lb'"],
  "production_guidance": {{
    "commodity": "main product the guidance refers to, e.g. copper",
    "unit": "unit as written, e.g. 'million lbs' or 'koz'",
    "last_full_year_actual": "number: production/sales for the most recent COMPLETED full year, same unit, or null",
    "guided_full_year": "number: management's guidance for the NEXT or CURRENT full year, same unit (use the midpoint of a range), or null",
    "guided_period": "e.g. '2027'",
    "quote": "short exact quote containing the guidance"
  }},
  "aisc_or_c1": {{
    "value": "number: the company's MAIN consolidated all-in unit cost for its main metal in the most recent period — gold/silver: AISC per ounce (by-product basis if both given); copper: C1 / unit net cash cost per pound. null if not stated",
    "unit": "e.g. 'USD/oz', 'USD/lb', 'USD/t'",
    "basis": "metric name as written, e.g. 'AISC by-product', 'C1 net of by-products', 'unit net cash cost'",
    "period": "e.g. 'Q3 2026', 'FY2025'"
  }},
  "reserves": {{
    "contained_metal": "number: proven + probable reserves of the main metal (contained, attributable if stated), or null",
    "unit": "e.g. 'Moz', 'koz', 'Mlbs', 'kt' — same family of unit as annual_production_actual if possible",
    "as_of": "date of the reserve estimate, e.g. '2025-12-31'"
  }},
  "annual_production_actual": {{
    "value": "number: main-metal production for the most recent COMPLETED full year, or null",
    "unit": "same unit as reserves if possible",
    "year": "e.g. '2025'"
  }},
  "thesis_risks": {{
    "guidance_cut": "true if production/sales guidance was lowered or cost guidance raised vs the prior guidance, else false",
    "operation_suspended_or_closed": "true if a mine/operation was suspended, closed, or put on care and maintenance, else false",
    "large_impairment": "true if a material impairment or write-down was recorded, else false",
    "financing_stress": "true if covenant issues, going-concern doubt, or emergency financing/dilution is described, else false",
    "evidence": ["short exact quotes supporting any true item"]
  }}
}}
Only fill production_guidance numbers if both appear in the text in the same unit; otherwise use null.

FILING TEXT:
{text}
"""


def is_configured() -> bool:
    return bool(LLM_API_KEY)


def html_to_text(html: str) -> str:
    html = re.sub(r"(?is)<(script|style|ix:header).*?</\1>", " ", html)
    html = re.sub(r"(?i)<br\s*/?>|</(p|div|tr|li|h\d)>", "\n", html)
    text = re.sub(r"<[^>]+>", " ", html)
    text = unescape(text)
    text = re.sub(r"[ \t\xa0]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n\n", text)
    return text.strip()


MDA_RE = re.compile(r"(?i)management[’'`s]{0,2}\s+discussion\s+(and|&)\s+analysis|operating\s+and\s+financial\s+review")


def _has_mda(cik: str, accession: str, doc: str) -> bool:
    html = http.get(edgar.filing_url(cik, accession, doc), as_json=False, max_age_hours=24 * 30)
    return bool(MDA_RE.search(html_to_text(html[:400_000])[:60_000]))


def _mda_exhibit(cik: str, accession: str, primary: str, annual: bool = False) -> str | None:
    """Foreign filers (40-F, 20-F, 6-K) put the MD&A in exhibits. Find it."""
    idx = http.get(f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{accession.replace('-', '')}/index.json",
                   max_age_hours=24 * 30)
    docs = [d for d in idx["directory"]["item"]
            if d["name"].lower().endswith((".htm", ".html")) and not re.match(r"R\d+\.htm", d["name"])
            and "index" not in d["name"] and int(d.get("size") or 0) > 40_000]
    docs.sort(key=lambda d: -int(d["size"]))
    # Exhibits first: cover pages often *mention* the MD&A without containing it.
    names = [d["name"] for d in docs if d["name"] != primary][:5] + [primary]
    for name in names:
        if _has_mda(cik, accession, name):
            return name
    return docs[0]["name"] if (annual and docs) else None


def latest_periodic_filing(cik: str, max_6k: int = 10) -> dict | None:
    """Most recent filing that contains an MD&A.

    US filers: latest 10-Q/10-K. Foreign filers: the newer of the annual
    40-F/20-F and the latest 6-K whose exhibits contain an MD&A (quarterly report).
    """
    sub = edgar.get_submissions(cik)
    r = sub["filings"]["recent"]
    checked_6k = 0
    for i, form in enumerate(r["form"]):
        rec = {"form": form, "filed": r["filingDate"][i], "accession": r["accessionNumber"][i],
               "document": r["primaryDocument"][i], "report_date": r["reportDate"][i]}
        if form in ("10-Q", "10-K"):
            return rec
        if form in ("40-F", "20-F") or (form == "6-K" and checked_6k < max_6k):
            if form == "6-K":
                checked_6k += 1
            try:
                doc = _mda_exhibit(cik, rec["accession"], rec["document"], annual=form != "6-K")
            except Exception:
                doc = None
            if doc:
                rec["document"] = doc
                return rec
    return None


def recent_filings(cik: str, n: int = 12) -> list[dict]:
    sub = edgar.get_submissions(cik)
    r = sub["filings"]["recent"]
    out = []
    for i, form in enumerate(r["form"]):
        if form in PERIODIC_FORMS or form in ("8-K",):
            out.append({"form": form, "filed": r["filingDate"][i], "accession": r["accessionNumber"][i],
                        "document": r["primaryDocument"][i],
                        "url": edgar.filing_url(cik, r["accessionNumber"][i], r["primaryDocument"][i])})
        if len(out) >= n:
            break
    return out


def _extract_relevant(text: str) -> str:
    """Prefer MD&A / operations sections; fall back to the start of the document."""
    if len(text) <= MAX_CHARS:
        return text
    m = re.search(r"(?i)management[’'`s]{0,2}\s+discussion\s+and\s+analysis", text[5000:])
    start = (m.start() + 5000) if m else 0
    return text[start:start + MAX_CHARS]


class LLMError(RuntimeError):
    """An LLM call failed for a reason the user can fix or should know about."""


def _post(body: dict) -> dict:
    import time
    for attempt in range(3):          # retry temporary server errors (502/503/504) with backoff
        resp = requests.post(f"{LLM_BASE_URL.rstrip('/')}/chat/completions",
                             headers={"Authorization": f"Bearer {LLM_API_KEY}"}, json=body, timeout=180)
        if resp.status_code not in (500, 502, 503, 504) or attempt == 2:
            break
        time.sleep(3 * (attempt + 1))
    if resp.status_code == 401:
        raise LLMError("DeepSeek rejected the API key (401). Re-enter DEEPSEEK_API_KEY in Render → "
                       "filing-agent-9p6e → Environment: paste only the key (starts with 'sk-'), "
                       "no quotes or spaces, and check it is still active on platform.deepseek.com.")
    if resp.status_code == 402:
        raise LLMError("DeepSeek says the account balance is used up (402). Top up at platform.deepseek.com.")
    if resp.status_code == 429:
        raise LLMError("DeepSeek is rate-limiting requests (429). Try again in a minute.")
    resp.raise_for_status()
    return resp.json()


def chat(messages: list[dict], model: str = LLM_MODEL_SMART, json_mode: bool = True,
         temperature: float = 0.1) -> str:
    if not LLM_API_KEY:
        raise RuntimeError("DEEPSEEK_API_KEY is not set")
    body = {"model": model, "messages": messages, "temperature": temperature}
    if json_mode:
        body["response_format"] = {"type": "json_object"}
    return _post(body)["choices"][0]["message"]["content"]


def chat_message(messages: list[dict], model: str, tools: list[dict] | None = None) -> dict:
    """One chat turn that may return tool calls. Returns the raw assistant message."""
    if not LLM_API_KEY:
        raise RuntimeError("DEEPSEEK_API_KEY is not set")
    body = {"model": model, "messages": messages, "temperature": 0.1}
    if tools:
        body["tools"] = tools
    return _post(body)["choices"][0]["message"]


def summarize_latest_filing(ticker: str, cik: str, name: str, force: bool = False) -> dict:
    filing = latest_periodic_filing(cik)
    if not filing:
        return {"error": "No periodic filing found"}
    cache = PROCESSED_DIR / "llm" / f"{ticker}_{filing['accession']}.json"
    cache.parent.mkdir(parents=True, exist_ok=True)
    if cache.exists() and not force:
        return json.loads(cache.read_text())
    if not is_configured():
        return {"error": "LLM not configured — set DEEPSEEK_API_KEY", "filing": filing}

    url = edgar.filing_url(cik, filing["accession"], filing["document"])
    html = http.get(url, as_json=False, max_age_hours=24 * 30)
    text = _extract_relevant(html_to_text(html))
    raw = chat([
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": USER_TEMPLATE.format(name=name, ticker=ticker, form=filing["form"],
                                                          filed=filing["filed"], text=text)},
    ])
    try:
        summary = json.loads(raw)
    except json.JSONDecodeError:
        summary = {"headline": raw[:500]}
    result = {"filing": {**filing, "url": url}, "summary": summary, "model": LLM_MODEL_SMART,
              "chars_analyzed": len(text)}
    cache.write_text(json.dumps(result, indent=2))
    return result
