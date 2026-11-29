# filing-agent

A fundamentals tool for **mining stocks**. It pulls company filings and commodity prices, then:

- shows each company's financial history (tables + charts, with hover explanations of every metric),
- gives each company two scores: **Quality** (leverage, margins, cash generation, returns, growth — ranked
  against peers) and **Value** (absolute, *through the cycle*: EV/EBITDA and FCF yield at long-run commodity
  prices, forward EV/EBITDA at the models' expected prices plus production guidance from filings, and the
  company's own valuation history),
- flags **opportunities = Quality ≥ 60 and Value ≥ 60**, and warns when earnings ride a commodity price peak,
- backtests the rules month by month since 2019 with point-in-time data (`python -m src.backtest`),
- lets you chat with each company's data (DeepSeek Flash, with tools to look up other companies and commodities),
- forecasts commodity prices with **established statistical models** (ARIMA, mean reversion to the
  cost-curve/incentive price, futures curve), backtested against a random walk,
- translates commodity scenarios into each company's EBITDA and next-quarter revenue,
- uses an LLM (DeepSeek by default) to **read** the latest filing: guidance, closures/expansions,
  unit costs and management's commodity-price views, with quotes.

Coverage: 31 copper, gold, silver, PGM, aluminium and diversified miners from the US, Canada,
Australia/UK and South Africa (all that file XBRL with the SEC, including 40-F and 20-F filers).

---

## Architecture

```
SEC EDGAR XBRL ─┐                      ┌─> fundamentals.py  ratios, TTM, sensitivity, scenarios, score
Yahoo prices   ─┼─> xbrl.py / market.py┤
FRED (IMF)     ─┘   (deterministic)    └─> forecast.py      ARIMA · mean reversion · futures · backtest
                                                  │
SEC filing text ───> llm.py (DeepSeek) ── reads & summarises text only, never produces numbers
                                                  │
                         pipeline.py ──> data/processed/*.json ──> api.py (FastAPI) ──> web/ (UI)
```

**Rule:** every number shown comes from a filed XBRL fact or a documented statistical model.
The LLM only reads text. Each metric keeps an audit trail of the XBRL concept it came from.

| Module | Job |
|---|---|
| `src/edgar.py` | SEC endpoints (tickers, submissions, company facts) |
| `src/xbrl.py` | Maps US-GAAP and IFRS concepts to standard metrics; derives Q4 and quarterly cash flow from YTD |
| `src/market.py` | Share prices, FX, commodity history (Yahoo, FRED), futures curves |
| `src/forecast.py` | Commodity models + rolling backtest + bear/base/bull scenarios |
| `src/fundamentals.py` | Ratios, commodity sensitivity, next-period estimate, flags, Quality/Value scoring |
| `src/valuation.py` | Long-run price deck (CPI-adjusted), normalised & forward earnings, own-history multiples, value score |
| `src/backtest.py` | Point-in-time monthly backtest of the screening rules |
| `src/chat.py` | Per-company chat with tool calls for other companies / commodities |
| `src/llm.py` | DeepSeek/OpenAI-compatible filing reader |
| `src/glossary.py` | Definitions shown in hover tooltips and the Learn page |
| `src/universe.py` | Company list and approximate commodity revenue mix |
| `src/pipeline.py` | Refresh everything; detects new filings |
| `src/api.py` + `web/` | API and UI ([design system](docs/DESIGN_SYSTEM.md)) |

## Setup

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env        # set SEC_USER_AGENT (name + email) and DEEPSEEK_API_KEY
python -m src.pipeline      # ~1 min: fetches and analyses all companies
uvicorn src.api:app --port 8000
# open http://localhost:8000
```

`python -m src.pipeline --llm` also summarises each company's latest filing (≈ $0.01–0.05 per filing on DeepSeek).
Run the pipeline on a schedule (cron / GitHub Actions) to pick up new filings automatically.

## Tests

```bash
pytest -v
```

## Known limitations (MVP)

- Commodity revenue mix per company is approximate (in `src/universe.py`) — next: extract segment revenue from filings.
- 40-F/20-F filers (most Canadian/Australian/South African companies) only have annual XBRL; quarterly comes later via PDF/6-K extraction.
- Companies that don't file with the SEC (e.g. TSX/ASX-only) need the planned PDF extraction pipeline (SEDAR+/ASX).
- Some companies don't tag every line item (e.g. a missing capex tag); the UI says when a TTM value falls back to the last fiscal year.
- Forecasts are statistical baselines, not predictions. The backtest shows how hard beating "no change" is.

This is a research and learning tool, not investment advice.

## SEC EDGAR API notes

- `User-Agent` with name and email is **required** (set `SEC_USER_AGENT`) — requests without it return 403
- Rate limit: 10 requests/second (the client throttles automatically)
- CIK must be zero-padded to 10 digits
