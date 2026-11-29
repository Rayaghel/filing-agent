"""Central configuration. Secrets and contact details come from environment variables."""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# Minimal .env loader (no extra dependency). Real environment variables win.
_env = ROOT / ".env"
if _env.exists():
    for _line in _env.read_text().splitlines():
        _line = _line.strip()
        if _line and not _line.startswith("#") and "=" in _line:
            _k, _v = _line.split("=", 1)
            os.environ.setdefault(_k.strip(), _v.strip().strip('"').strip("'"))
DATA_DIR = Path(os.environ.get("FILING_AGENT_DATA", ROOT / "data"))
CACHE_DIR = DATA_DIR / "cache"
PROCESSED_DIR = DATA_DIR / "processed"

# SEC asks automated clients to identify themselves with a contact in the User-Agent.
# Set SEC_USER_AGENT="Your Name your@email.com" in your environment / .env file.
SEC_USER_AGENT = os.environ.get("SEC_USER_AGENT", "filing-agent/0.1 admin@filing-agent.local")

# Any OpenAI-compatible chat API works; DeepSeek is the default.
def _clean_key(v: str) -> str:
    """Tolerate common paste mistakes: spaces/newlines, quotes, a 'Bearer ' prefix."""
    v = (v or "").strip().strip('"').strip("'").strip()
    return v[7:].strip() if v.lower().startswith("bearer ") else v


LLM_API_KEY = _clean_key(os.environ.get("DEEPSEEK_API_KEY", ""))
LLM_BASE_URL = os.environ.get("LLM_BASE_URL", "https://api.deepseek.com")
LLM_MODEL_FAST = os.environ.get("LLM_MODEL_FAST", "deepseek-flash")  # cheap: chat
LLM_MODEL_SMART = os.environ.get("LLM_MODEL_SMART", "deepseek-chat")

for d in (CACHE_DIR, PROCESSED_DIR):
    d.mkdir(parents=True, exist_ok=True)
