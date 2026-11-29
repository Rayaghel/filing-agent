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
  "unit_costs": ["any per-unit cost metrics stated, e.g. 'AISC $1,350/oz', 'C1 cost $1.60/lb'"]
}}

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


def latest_periodic_filing(cik: str) -> dict | None:
    sub = edgar.get_submissions(cik)
    r = sub["filings"]["recent"]
    for i, form in enumerate(r["form"]):
        if form in PERIODIC_FORMS and form != "6-K":
            return {"form": form, "filed": r["filingDate"][i], "accession": r["accessionNumber"][i],
                    "document": r["primaryDocument"][i], "report_date": r["reportDate"][i]}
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


def chat(messages: list[dict], model: str = LLM_MODEL_SMART, json_mode: bool = True) -> str:
    if not LLM_API_KEY:
        raise RuntimeError("DEEPSEEK_API_KEY is not set")
    body = {"model": model, "messages": messages, "temperature": 0.1}
    if json_mode:
        body["response_format"] = {"type": "json_object"}
    resp = requests.post(f"{LLM_BASE_URL.rstrip('/')}/chat/completions",
                         headers={"Authorization": f"Bearer {LLM_API_KEY}"}, json=body, timeout=180)
    resp.raise_for_status()
    return resp.json()["choices"][0]["message"]["content"]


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
