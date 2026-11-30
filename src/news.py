"""Recent news headlines from Google News search feeds (free, no key).

Only headlines, sources, dates and links are used — enough for the LLM to judge
the direction of each price driver and to spot published price forecasts.
"""
import email.utils
import re
import urllib.parse
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone

from src import http

FEED = "https://news.google.com/rss/search?q={q}&hl=en-US&gl=US&ceid=US:en"

QUERIES = {
    "copper": [
        "copper price outlook", "copper price forecast {next_year}", "copper mine supply disruption",
        "China copper demand", "copper smelter treatment charges", "LME copper inventories",
        "US dollar outlook", "Federal Reserve interest rates outlook", "China economy stimulus",
    ],
    "gold": [
        "gold price outlook", "gold price forecast {next_year}", "central bank gold buying",
        "gold ETF flows", "real yields gold", "US dollar outlook",
        "Federal Reserve interest rates outlook", "inflation expectations", "geopolitical risk markets",
    ],
}


def _clean_title(title: str, source: str) -> str:
    # Google appends " - Source" to titles
    if source and title.endswith(" - " + source):
        title = title[: -len(source) - 3]
    return re.sub(r"\s+", " ", title).strip()


def fetch(commodity: str, days: int = 14, per_query: int = 12, max_items: int = 70,
          as_of: date | None = None) -> list[dict]:
    """Deduplicated, newest-first headlines for a commodity's queries.

    With `as_of`, returns only news published in the `days` before that date
    (Google News `after:`/`before:` operators), so past dates can be replayed.
    """
    seen, items = set(), []
    ref = as_of or date.today()
    for template in QUERIES.get(commodity, []):
        q = template.format(next_year=ref.year + 1)
        if as_of:
            window = f"after:{(as_of - timedelta(days=days)).isoformat()} before:{(as_of + timedelta(days=1)).isoformat()}"
            url, max_age = FEED.format(q=urllib.parse.quote(f"{q} {window}")), 24 * 365
        else:
            url, max_age = FEED.format(q=urllib.parse.quote(f"{q} when:{days}d")), 3
        try:
            text = http.get(url, as_json=False, max_age_hours=max_age)
            root = ET.fromstring(text)
        except Exception:
            continue
        for it in root.findall(".//item")[:per_query]:
            source = (it.findtext("source") or "").strip()
            title = _clean_title(it.findtext("title") or "", source)
            key = re.sub(r"[^a-z0-9]", "", title.lower())[:80]
            if not title or key in seen:
                continue
            try:
                dt = email.utils.parsedate_to_datetime(it.findtext("pubDate"))
            except Exception:
                dt = datetime.now(timezone.utc)
            seen.add(key)
            if as_of and dt.date() > as_of:      # never let later news leak into a past date
                continue
            items.append({"title": title, "source": source, "date": dt.date().isoformat(),
                          "link": it.findtext("link") or "", "query": q, "_ts": dt.timestamp()})
    items.sort(key=lambda x: -x["_ts"])
    items = items[:max_items]
    for i, x in enumerate(items, 1):
        x["id"] = i
        x.pop("_ts", None)
    return items
