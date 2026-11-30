"""Small HTTP helper with on-disk caching and polite rate limiting."""
import hashlib
import json
import time
from pathlib import Path

import requests

from src.config import CACHE_DIR, SEC_USER_AGENT

_last_call: dict[str, float] = {}
BROWSER_UA = "Mozilla/5.0 (compatible; filing-agent/0.1)"


def _throttle(host: str, min_interval: float) -> None:
    now = time.monotonic()
    wait = _last_call.get(host, 0) + min_interval - now
    if wait > 0:
        time.sleep(wait)
    _last_call[host] = time.monotonic()


def get(url: str, *, max_age_hours: float = 12, as_json: bool = True, timeout: int = 30):
    """GET with a file cache. Returns parsed JSON (default) or text."""
    key = hashlib.sha1(url.encode()).hexdigest()
    path: Path = CACHE_DIR / f"{key}.{'json' if as_json else 'txt'}"
    if path.exists() and (time.time() - path.stat().st_mtime) < max_age_hours * 3600:
        text = path.read_text()
        return json.loads(text) if as_json else text

    host = url.split("/")[2]
    is_sec = host.endswith("sec.gov")
    _throttle(host, 0.12 if is_sec else 0.6 if host == "news.google.com" else 0.05)  # be polite to SEC / Google
    # SEC and FRED both want clients to identify themselves with a contact.
    ua = SEC_USER_AGENT if (is_sec or "stlouisfed" in host) else BROWSER_UA
    last_err = None
    for attempt in range(3):
        try:
            resp = requests.get(url, headers={"User-Agent": ua}, timeout=timeout)
            resp.raise_for_status()
            break
        except requests.RequestException as e:
            last_err = e
            if getattr(e, "response", None) is not None and e.response.status_code in (400, 403, 404):
                raise
            time.sleep(1.5 * (attempt + 1))
    else:
        raise last_err
    path.write_text(resp.text)
    return resp.json() if as_json else resp.text
