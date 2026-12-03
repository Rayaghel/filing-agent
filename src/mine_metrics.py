"""Mining-specific fundamentals: unit costs, margin of safety, cost-curve position,
guidance delivery and reserve life.

Inputs are the cached LLM filing summaries (company JSON field llm.summary) —
no LLM call is made here. Two paths:

  1. structured fields (aisc_or_c1, reserves, annual_production_actual) that the
     extended prompt in src/llm.py asks for — present only after the next filing
     refresh with the LLM on;
  2. a deterministic text parser over llm.summary.unit_costs (free-text strings
     such as "Gold AISC $1,963/oz (Q3 2026)") used when (1) is missing.

Main cost per unit:
  gold / silver miners -> all-in sustaining cost (AISC) per ounce, consolidated,
                          by-product basis, most recent period;
  copper miners        -> C1 / unit net cash cost per pound (net of by-product
                          credits), plus all-in sustaining cost when disclosed.

Limits (shown in the UI): the LLM extracted the strings, so a misread number is
possible; companies define AISC / C1 slightly differently; by-product credits
move with other metal prices; the cost is one period (often one quarter).

Run:  python -m src.mine_metrics          (prints the parsed table, appends history)
"""
import json
import math
import re
from datetime import datetime, timezone

from src.config import PROCESSED_DIR
from src.universe import company_list

COMPANY_DIR = PROCESSED_DIR / "companies"
COMMODITY_DIR = PROCESSED_DIR / "commodities"
LLM_DIR = PROCESSED_DIR / "llm"
HISTORY_PATH = PROCESSED_DIR / "costs_history.json"

LB_PER_TONNE = 2204.62
STREAMERS = {"WPM", "FNV", "RGLD", "TFPM"}   # cost per GEO = contracted purchase price, not a mining cost
COVERED = ("gold", "copper", "silver")
MIN_FOR_QUARTILES = 4

NOTE = ("Costs are read from the latest filing summary (LLM-extracted text, parsed deterministically). "
        "Companies define AISC and C1 slightly differently; by-product credits move with other metal prices; "
        "a single quarter can be noisy. Spot and the 10-year inflation-adjusted average come from the "
        "commodity pages.")

# ------------------------------------------------------------------ text parsing

USD = re.compile(r"(?<![A-Za-z])(?:US)?\$\s?(\(?)\s?(\d[\d,]*(?:\.\d+)?)\s?(\)?)")
RANGE_TAIL = re.compile(r"^\s*(?:-|–|to)\s*(?:US)?\$?\s?(\d[\d,]*(?:\.\d+)?)")
GUIDANCE = re.compile(r"(?i)guidance|previously|outlook|expected|forecast|target")
PROJECT = re.compile(r"(?i)run rate|mine life|first five years|feasibility|full production|life of mine|LOM")
GENERIC_FIRST = {"aisc", "aisc/oz", "gold", "consolidated", "attributable", "all-in", "all", "total", "nine",
                 "ytd", "adjusted", "cash", "on-mine", "aic", "sustaining", "group", "copper", "silver",
                 "operating", "unit", "c1", "mined", "net", "production", "cost", "costs", "first", "q1",
                 "q2", "q3", "q4", "h1", "h2", "2024", "2025", "2026", "2027", "company", "by-product"}

METRICS = {
    # key -> (regex for the label, basis text)
    "aisc": (re.compile(r"(?i)\bAISC\b|all[- ]in sustaining"), "AISC"),
    "aic": (re.compile(r"(?i)\bAIC\b|all[- ]in cost"), "AIC (all-in cost: includes growth capex, so higher than AISC)"),
    "c1": (re.compile(r"(?i)\bC1\b"), "C1 cash cost"),
    "net_cash": (re.compile(r"(?i)unit net cash cost|net cash unit cost|net of by-product"),
                 "unit net cash cost (net of by-product credits, ~C1)"),
    "cash": (re.compile(r"(?i)\bcash costs?\b"), "cash cost (company definition)"),
    "cas": (re.compile(r"(?i)\bCAS\b|costs? applicable to sales"),
            "costs applicable to sales (excludes sustaining capex — understates AISC)"),
}


def _period_of(text: str, allow_colon: bool = False):
    """Most specific period mentioned in text -> (sort_key 'YYYY-MM', granularity, label) or None."""
    pats = [
        (r"\bQ([1-4])\s*[' ]?(20\d\d)\b", lambda m: (int(m.group(2)), int(m.group(1)) * 3, 3)),
        (r"\b([1-4])Q\s?(\d\d)\b", lambda m: (2000 + int(m.group(2)), int(m.group(1)) * 3, 3)),
        (r"\bH([12])\s*(20\d\d)\b", lambda m: (int(m.group(2)), int(m.group(1)) * 6, 2)),
        (r"(?i)\b(?:first\s+)?(?:nine months|9M)(?:\s+of)?\s*(20\d\d)\b", lambda m: (int(m.group(1)), 9, 1)),
        (r"(?i)\b(?:first half|six months)(?:\s+of)?\s*(20\d\d)\b", lambda m: (int(m.group(1)), 6, 1)),
        (r"(?i)\bYTD\s*(20\d\d)\b", lambda m: (int(m.group(1)), 9, 0)),
        (r"(?i)\b(?:FY|fiscal year|full year)\s*(20\d\d)\b", lambda m: (int(m.group(1)), 12, 1)),
        (r"\((20\d\d)\)", lambda m: (int(m.group(1)), 12, 1)),
    ]
    best = None
    for p, f in pats:
        for m in re.finditer(p, text):
            # "(H1 2025: $1,676)" labels the value that FOLLOWS, not the one before
            if not allow_colon and re.match(r"\s*:", text[m.end():]):
                continue
            y, mo, g = f(m)
            cand = (f"{y}-{mo:02d}", g, m.group(0).strip("()"))
            if best is None or (m.start(), 0) < (best[3], 0):
                best = (*cand, m.start())
    return best[:3] if best else None


def _unit_of(text: str) -> str | None:
    t = text.lower()
    if re.search(r"/\s?lb|per pound|\blbs?\b|pound", t):
        return "lb"
    if re.search(r"/\s?(?:metric )?(?:tonne|t\b|ton\b)|per (?:metric )?(?:tonne|ton)\b", t):
        return "t"
    if re.search(r"/\s?(?:au |ag )?oz|ounce|/geo|\bgeo\b|/2eoz|/4eoz", t):
        return "oz"
    return None


def _segments(s: str):
    """Split a unit-cost string into (label_text, value_text) segments on ';'.
    A segment with no metric keyword inherits the previous label ("AISC $1,687 (2025); $1,794 (H1 2026)")."""
    out, last_label = [], ""
    for seg in s.split(";"):
        has_kw = any(rx.search(seg) for rx, _ in METRICS.values())
        if has_kw:
            st = seg.strip()
            first = (re.split(r"[\s:(/]+", st) or [""])[0].lower()
            if last_label and (first in ("aisc", "all-in", "aic", "c1", "net", "cash", "total")
                               and not st[:1].isupper() or first in ("aisc", "all-in", "aic", "c1")):
                last_label = last_label + " " + seg     # "Total Silver cash cost ...; AISC $14.34" keeps "Total"
            else:
                last_label = seg
            out.append((last_label, seg))
        else:
            out.append((last_label + " " + seg, seg))
    return out


def _values(seg: str):
    """USD values in a segment with the period written after each one ("$A - $B" -> midpoint)."""
    vals = list(USD.finditer(seg))
    out, i = [], 0
    while i < len(vals):
        m = vals[i]
        v = float(m.group(2).replace(",", ""))
        if m.group(1) == "(" and m.group(3) == ")":
            v = -v
        nxt = i + 1
        rng = RANGE_TAIL.match(seg[m.end():])
        is_range = False
        if rng:
            v = (v + float(rng.group(1).replace(",", ""))) / 2
            is_range = True
            while nxt < len(vals) and vals[nxt].start() < m.end() + rng.end():
                nxt += 1
        tail_end = vals[nxt].start() if nxt < len(vals) else len(seg)
        tail = seg[m.end():tail_end]
        head = seg[max(0, m.start() - 14):m.start()]
        per = None
        hm = re.search(r"(Q[1-4]\s*20\d\d|H[12]\s*20\d\d|20\d\d)\s*:\s*$", head)
        if hm:
            per = _period_of(hm.group(1) + " ")
        per = per or _period_of(tail)
        out.append({"value": v, "period": per, "range": is_range, "pos": m.start(),
                    "unit": _unit_of(tail[:40]) or _unit_of(seg)})
        i = nxt
    return out


def _metric_value_text(seg: str, rx) -> str:
    """Text from the metric keyword onward (so 'C1 $1,892/oz and AISC $3,607/oz' -> '$3,607/oz')."""
    m = rx.search(seg)
    if not m:
        return ""
    rest = seg[m.end():]
    # stop at the next different metric keyword
    stops = [r.search(rest) for k, (r, _) in METRICS.items() if r is not rx]
    stops = [x.start() for x in stops if x and x.start() > 0]
    if stops:
        nxt = min(stops)
        # only cut if a value already appeared before the next keyword
        if USD.search(rest[:nxt]):
            rest = rest[:nxt]
    return rest


def _site_like(label: str) -> bool:
    w = re.split(r"[\s:(]+", label.strip())
    first = w[0].lower() if w and w[0] else ""
    if not first or first in GENERIC_FIRST or first.startswith("$"):
        return False
    return label.strip()[0].isupper() or first in ("u.s.",)


OTHER_METALS = {
    "gold": r"(?i)silver|\bAg\b|copper|/lb|zinc|lead|PGM|2Eoz|4Eoz|molybdenum|cobalt|palladium|platinum",
    "silver": r"(?i)\bgold\b(?!\s*equivalent)|\bAu\b|copper|/lb|zinc|lead|PGM|molybdenum",
    "copper": r"(?i)\bgold\b|silver|zinc|molybdenum|lead|/oz|ounce",
}


def _candidates(strings: list[str], commodity: str, metric_keys: list[str]) -> list[dict]:
    out = []
    for si, s in enumerate(strings or []):
        if not isinstance(s, str):
            continue
        pm = re.match(r"\s*([^:$]{0,30}?)\s*:", s)           # "Nine months 2026: ..." prefix
        ctx = (_period_of(pm.group(1) + " ") if pm else None) or _period_of(s)
        for gi, (label, segtxt) in enumerate(_segments(s)):
            for mk in metric_keys:
                rx, basis = METRICS[mk]
                if not rx.search(label):
                    continue
                # metal filter: the label must be about this commodity
                lab_l = label.lower()
                mentions_self = commodity in lab_l or (commodity == "gold" and re.search(r"(?i)\bAu\b", label))
                if re.search(OTHER_METALS[commodity], label) and not mentions_self:
                    continue
                if commodity == "silver" and not mentions_self:
                    continue
                if mk == "cash" and re.search(r"(?i)sustaining", label):
                    continue
                if mk == "aisc" and re.search(r"(?i)\bAIC\b", label) and not re.search(r"(?i)\bAISC\b", label):
                    continue
                vtext = _metric_value_text(segtxt, rx) if rx.search(segtxt) else segtxt
                vals = _values(vtext)
                if not vals:
                    continue
                own_ytd = re.search(r"(?i)nine months|six months|\bytd\b|first half", segtxt)
                for v in vals:   # value with no period of its own -> the string's period
                    if v["period"] is None and ctx and not own_ytd:
                        v["period"] = ctx
                score = 0.0
                if re.search(r"(?i)consolidated|\btotal\b|company|group", label):
                    score += 3
                if re.search(r"(?i)by-product", label):
                    score += 1
                if re.search(r"(?i)attributable", label):
                    score += 0.5
                if re.search(r"(?i)segment", label):
                    score += 2
                if re.search(r"(?i)non-managed|joint venture|excluding|excl\.", label):
                    score -= 2
                if re.search(r"(?i)per\s+(gold\s+)?equivalent|/GEO|\bGEO", label):
                    score -= 0.5
                if _site_like(label):
                    score -= 3
                guidance = bool(GUIDANCE.search(label))
                if PROJECT.search(label):
                    continue
                for v in vals:
                    unit = v["unit"]
                    if commodity == "copper" and unit == "oz":
                        continue
                    if commodity in ("gold", "silver") and unit in ("lb", "t"):
                        continue
                    out.append({"metric": mk, "basis": basis, "value": v["value"], "unit": unit,
                                "period": v["period"], "range": v["range"], "guidance": guidance or v["range"],
                                "score": score, "order": (si, gi, v["pos"]), "source": s})
    return out


def _pick(cands: list[dict], default_period: str = "") -> dict | None:
    if not cands:
        return None
    def key(c):
        p = c["period"]
        # an unstated period is taken as the filing's own period, ranked below an explicit one
        pk = (p[0], p[1]) if p else (default_period, 0)
        return (c["score"], pk, tuple(-x for x in c["order"]))
    return max(cands, key=key)


def _to_spot_unit(value: float, unit: str | None, commodity: str) -> tuple[float, str, str | None]:
    """Convert to the unit the commodity spot price is quoted in."""
    if commodity == "copper" and unit == "t":
        return value / LB_PER_TONNE, "USD/lb", f"converted from ${value:,.0f}/t ÷ {LB_PER_TONNE}"
    return value, ("USD/lb" if commodity == "copper" else "USD/oz"), None


def _fmt_period(p, filing: dict) -> str:
    if p:
        return p[2]
    rd = (filing or {}).get("report_date") or ""
    return f"period not stated (filing for period ending {rd})" if rd else "period not stated"


def main_commodity(mix: dict) -> str | None:
    if not mix:
        return None
    return max(mix, key=lambda k: mix[k])


def parse_costs(summary: dict, commodity: str, filing: dict | None = None) -> dict:
    """Main all-in cost per unit for one company's filing summary."""
    strings = (summary or {}).get("unit_costs") or []
    res = {"commodity": commodity, "status": "not_parsed", "cost": None, "unit": None, "basis": None,
           "period": None, "source": None, "all_in": None, "guidance_cost": None, "method": None}

    # 1) structured field from the extended prompt (future runs)
    st = (summary or {}).get("aisc_or_c1")
    if isinstance(st, dict) and isinstance(st.get("value"), (int, float)):
        unit = str(st.get("unit") or "").lower()
        u = "lb" if "lb" in unit or "pound" in unit else "t" if "t" == unit or "tonne" in unit else "oz"
        val, spot_unit, conv = _to_spot_unit(float(st["value"]), u, commodity)
        res.update(status="ok", cost=val, unit=spot_unit, basis=str(st.get("basis") or "as stated"),
                   period=str(st.get("period") or _fmt_period(None, filing)), source="structured LLM field aisc_or_c1",
                   method="structured", conversion=conv)

    # unstated period -> the last quarter-end on or before the filing's report date
    rd = str((filing or {}).get("report_date") or "")
    dp = f"{rd[:4]}-{(int(rd[5:7]) - (int(rd[5:7]) % 3)) or 0:02d}" if len(rd) >= 7 else ""
    if rd[5:10] in ("03-31", "06-30", "09-30", "12-31"):
        dp = rd[:7]
    elif dp.endswith("-00"):
        dp = f"{int(rd[:4]) - 1}-12"
    if commodity in ("gold", "silver"):
        order = [["aisc"], ["aic"], ["cas", "cash"]]
    else:
        order = [["c1"], ["net_cash"], ["cash"]]
    all_cands = []
    for keys in order:
        all_cands += _candidates(strings, commodity, keys)
    actual = [c for c in all_cands if not c["guidance"]]
    guide = [c for c in all_cands if c["guidance"]]

    if res["status"] != "ok":
        for keys in order:
            pick = _pick([c for c in actual if c["metric"] in keys], dp)
            if pick:
                break
        else:
            pick = None
        if pick:
            val, spot_unit, conv = _to_spot_unit(pick["value"], pick["unit"], commodity)
            res.update(status="ok", cost=val, unit=spot_unit, basis=pick["basis"],
                       period=_fmt_period(pick["period"], filing), source=pick["source"], method="text",
                       conversion=conv)
        else:
            g = _pick(guide)
            if g:
                val, spot_unit, conv = _to_spot_unit(g["value"], g["unit"], commodity)
                res.update(status="guidance_only", cost=val, unit=spot_unit,
                           basis=g["basis"] + " — management guidance (midpoint), no reported actual in summary",
                           period=_fmt_period(g["period"], filing), source=g["source"], method="text", conversion=conv)

    g = _pick(guide)
    if g:
        val, _, _ = _to_spot_unit(g["value"], g["unit"], commodity)
        res["guidance_cost"] = {"value": val, "basis": g["basis"], "source": g["source"],
                                "period": _fmt_period(g["period"], filing)}

    if commodity == "copper":   # all-in sustaining per lb, if disclosed
        ai = _pick([c for c in _candidates(strings, "copper", ["aisc"]) if not c["guidance"]], dp)
        if ai and ai["unit"] in ("lb", "t"):
            val, _, conv = _to_spot_unit(ai["value"], ai["unit"], "copper")
            res["all_in"] = {"value": val, "source": ai["source"], "period": _fmt_period(ai["period"], filing),
                             "conversion": conv}
    if res["status"] == "not_parsed":
        res["reason"] = ("no per-unit cost in the filing summary" if not strings else
                         f"no {commodity} {'AISC' if commodity != 'copper' else 'C1 / net cash cost'} found in: "
                         + "; ".join(s[:80] for s in strings[:3]))
    return res


# ------------------------------------------------------------------ prices

def _deck(key: str) -> dict:
    p = COMMODITY_DIR / f"{key}.json"
    if not p.exists():
        return {}
    d = json.loads(p.read_text())
    deck = d.get("deck") or {}
    return {"spot": deck.get("spot") or d.get("spot"), "long_run": deck.get("long_run"),
            "unit": d.get("unit"), "as_of": (d.get("history") or {}).get("dates", [None])[-1]}


# ------------------------------------------------------------------ guidance & reserves

def _num(x):
    try:
        return float(x) if x is not None and not (isinstance(x, float) and math.isnan(x)) else None
    except (TypeError, ValueError):
        return None


def _guidance_cue(quote: str | None) -> str | None:
    q = (quote or "").lower()
    if not q or q == "not disclosed":
        return None
    if re.search(r"low(er)? end|bottom of", q):
        return "tracking at the low end of the range"
    if re.search(r"revised|lowered|reduced|cut", q) and "previously" in q:
        return "guidance revised (see quote)"
    if re.search(r"upper end|high end|top of|raised|increased", q):
        return "tracking at the upper end / raised"
    if re.search(r"on track|unchanged|remains|reaffirm|maintain", q):
        return "on track / unchanged"
    return None


def _history_records(ticker: str) -> list[dict]:
    """Past filing summaries for this ticker: LLM caches on disk + the costs history file."""
    recs = []
    for p in sorted(LLM_DIR.glob(f"{ticker}_*.json")):
        try:
            d = json.loads(p.read_text())
            recs.append({"filed": (d.get("filing") or {}).get("filed"), "summary": d.get("summary") or {}})
        except Exception:
            pass
    hist = _load_history()
    for k, r in hist.items():
        if r.get("ticker") == ticker and r.get("summary_fields"):
            recs.append({"filed": r.get("filed"), "summary": r["summary_fields"]})
    seen, out = set(), []
    for r in sorted(recs, key=lambda r: r["filed"] or ""):
        if r["filed"] in seen:
            continue
        seen.add(r["filed"])
        out.append(r)
    return out


def _norm_unit(u) -> str:
    return re.sub(r"[^a-z]", "", str(u or "").lower())


def guidance_delivery(ticker: str, summary: dict) -> dict:
    pg = (summary or {}).get("production_guidance") or {}
    cur = {"commodity": pg.get("commodity"), "unit": pg.get("unit"),
           "guided_full_year": _num(pg.get("guided_full_year")), "guided_period": pg.get("guided_period"),
           "last_full_year_actual": _num(pg.get("last_full_year_actual")), "quote": pg.get("quote"),
           "cue": _guidance_cue(pg.get("quote"))}
    if cur["quote"] in (None, "not disclosed") and cur["guided_full_year"] is None:
        cur = None
    # guided vs actual: guidance for year Y from an earlier filing vs the actual for Y from a later one
    recs = _history_records(ticker)
    guided = {}   # year -> (value, unit, filed)
    pairs = []
    for r in recs:
        s = r["summary"]
        g = s.get("production_guidance") or {}
        gy = str(g.get("guided_period") or "")[:4]
        if gy.isdigit() and _num(g.get("guided_full_year")) is not None:
            guided.setdefault(gy, (_num(g["guided_full_year"]), _norm_unit(g.get("unit")), r["filed"]))
        act = s.get("annual_production_actual") or {}
        ay = str(act.get("year") or "")[:4]
        av, au = _num(act.get("value")), _norm_unit(act.get("unit"))
        if not ay and _num(g.get("last_full_year_actual")) is not None and gy.isdigit():
            ay, av, au = str(int(gy) - 1), _num(g["last_full_year_actual"]), _norm_unit(g.get("unit"))
        if ay in guided and av is not None and guided[ay][1] == au and guided[ay][2] != r["filed"]:
            gv = guided[ay][0]
            pairs.append({"year": ay, "guided": gv, "actual": av, "unit": g.get("unit") or act.get("unit"),
                          "delivery": av / gv - 1 if gv else None, "guided_in": guided[ay][2], "actual_in": r["filed"]})
    return {"current": cur, "delivered": pairs, "filings_seen": len(recs),
            "note": None if pairs else "Not enough history yet: guided-vs-actual needs the guidance from one "
                                        "year's filings and the actual from the next. History is now stored per "
                                        "filing, so this fills in as new filings arrive."}


def reserve_life(summary: dict) -> dict:
    res = (summary or {}).get("reserves") or {}
    prod = (summary or {}).get("annual_production_actual") or {}
    rv, pv = _num(res.get("contained_metal") if "contained_metal" in res else res.get("value")), _num(prod.get("value"))
    if rv is None or pv is None or pv <= 0:
        return {"years": None, "note": "not yet extracted — appears after the next filing refresh",
                "reserves": res or None, "production": prod or None}
    if _norm_unit(res.get("unit")) != _norm_unit(prod.get("unit")):
        return {"years": None, "note": f"units differ ({res.get('unit')} vs {prod.get('unit')}) — not computed",
                "reserves": res, "production": prod}
    return {"years": rv / pv, "reserves": res, "production": prod,
            "note": "proven + probable reserves ÷ last full-year production; ignores mine plans, grades and new discoveries"}


# ------------------------------------------------------------------ universe

def _company_files():
    for c in company_list():
        p = COMPANY_DIR / f"{c['ticker']}.json"
        if p.exists():
            yield c, json.loads(p.read_text())


def for_company(c: dict, a: dict, decks: dict) -> dict:
    t = c["ticker"]
    mix = a.get("mix") or c.get("mix") or {}
    llm = a.get("llm") or {}
    summary = llm.get("summary") or {}
    filing = llm.get("filing") or {}
    comm = main_commodity(mix)
    row = {"ticker": t, "name": c["name"], "commodity": comm, "filing": {k: filing.get(k) for k in
           ("form", "filed", "accession", "report_date", "url")} if filing else None,
           "streamer": t in STREAMERS}
    if not summary:
        row.update(status="no_summary", reason="no LLM filing summary cached for this company yet")
    elif comm not in COVERED:
        row.update(status="not_covered", reason=f"main commodity is {comm or 'unknown'}: cost curve covers gold, copper, silver only")
    else:
        row.update(parse_costs(summary, comm, filing))
        if t in STREAMERS and row.get("cost") is not None:
            row["basis"] = "stream cash cost per oz/GEO (contracted purchase price, not a mining cost)"
    row["guidance"] = guidance_delivery(t, summary) if summary else None
    row["reserve_life"] = reserve_life(summary)

    d = decks.get(comm) or {}
    cost = row.get("cost")
    if cost is not None and d.get("spot"):
        be = cost
        if comm == "copper":
            if row.get("all_in"):
                be = row["all_in"]["value"]
                row["breakeven_basis"] = "reported all-in sustaining cost per lb"
            else:
                row["breakeven_basis"] = ("C1 only — excludes sustaining capex, royalties and corporate costs, "
                                          "so the true break-even is higher")
        else:
            row["breakeven_basis"] = row.get("basis")
        spot, lr = d["spot"], d.get("long_run")
        row.update({
            "spot": spot, "long_run_price": lr, "price_unit": d.get("unit"), "price_as_of": d.get("as_of"),
            "breakeven": be,
            "cost_margin": (spot - cost) / spot,
            "margin_of_safety": 1 - be / spot,                      # % fall in price before the break-even line
            "margin_at_long_run": (lr - be) / lr if lr else None,   # margin if price reverts to 10y real avg
            "long_run_above_breakeven": (lr > be) if lr else None,
        })
    return row


def compute_universe() -> dict:
    decks = {k: _deck(k) for k in COVERED}
    rows = [for_company(c, a, decks) for c, a in _company_files()]
    # cost-curve quartile within each commodity, only on a comparable basis and excluding streamers
    rankable = {"gold": ("AISC",), "silver": ("AISC",), "copper": ("C1 cash cost", "unit net cash cost", "cash cost")}
    curves = {}
    for comm, bases in rankable.items():
        pts = [r for r in rows if r.get("commodity") == comm and r.get("status") == "ok" and not r["streamer"]
               and any(str(r.get("basis") or "").startswith(b) for b in bases)]
        pts.sort(key=lambda r: r["cost"])
        n = len(pts)
        for i, r in enumerate(pts):
            r["cost_rank"] = i + 1
            r["cost_rank_of"] = n
            r["cost_quartile"] = math.ceil((i + 1) / n * 4) if n >= MIN_FOR_QUARTILES else None
        curves[comm] = {
            "commodity": comm, "unit": "USD/lb" if comm == "copper" else "USD/oz",
            "spot": decks.get(comm, {}).get("spot"), "long_run": decks.get(comm, {}).get("long_run"),
            "basis": "C1 / unit net cash cost (net of by-products)" if comm == "copper" else "AISC per ounce",
            "points": [{"ticker": r["ticker"], "cost": r["cost"], "breakeven": r.get("breakeven"),
                        "period": r.get("period"), "quartile": r.get("cost_quartile")} for r in pts],
            "excluded": [{"ticker": r["ticker"], "reason": (
                "streamer (purchase price, not a mining cost)" if r["streamer"] else
                f"different cost basis: {r.get('basis')}" if r.get("status") in ("ok", "guidance_only") else
                r.get("reason") or r.get("status"))}
                for r in rows if r.get("commodity") == comm and r not in pts],
        }
    for r in rows:
        if "cost_quartile" not in r:
            r["cost_quartile"] = None
    return {"updated": datetime.now(timezone.utc).isoformat(), "rows": rows, "curves": curves, "note": NOTE,
            "predictive_test": predictive_test()}


def for_ticker(ticker: str) -> dict | None:
    u = compute_universe()
    row = next((r for r in u["rows"] if r["ticker"] == ticker.upper()), None)
    if row is None:
        return None
    return {**row, "curve": u["curves"].get(row.get("commodity")), "note": u["note"],
            "predictive_test": u["predictive_test"]}


def screener_cols(row: dict | None) -> dict:
    row = row or {}
    return {"cost_margin": row.get("cost_margin"), "cost_quartile": row.get("cost_quartile"),
            "unit_cost": row.get("cost"), "unit_cost_unit": row.get("unit")}


# ------------------------------------------------------------------ history (per filing)

def _load_history() -> dict:
    try:
        return json.loads(HISTORY_PATH.read_text())
    except Exception:
        return {}


def record_history(universe: dict | None = None) -> int:
    """Append each company's parsed costs keyed ticker|filing date. Returns the number of new keys."""
    universe = universe or compute_universe()
    hist = _load_history()
    added = 0
    summaries = {c["ticker"]: (a.get("llm") or {}).get("summary") or {} for c, a in _company_files()}
    for r in universe["rows"]:
        f = r.get("filing") or {}
        if not f.get("filed"):
            continue
        key = f"{r['ticker']}|{f['filed']}"
        s = summaries.get(r["ticker"], {})
        rec = {"ticker": r["ticker"], "filed": f["filed"], "accession": f.get("accession"),
               "report_date": f.get("report_date"), "commodity": r.get("commodity"), "status": r.get("status"),
               "cost": r.get("cost"), "unit": r.get("unit"), "basis": r.get("basis"), "period": r.get("period"),
               "all_in": (r.get("all_in") or {}).get("value"), "spot_at_record": r.get("spot"),
               "cost_margin_at_record": r.get("cost_margin"),
               "summary_fields": {k: s.get(k) for k in ("production_guidance", "aisc_or_c1", "reserves",
                                                       "annual_production_actual", "unit_costs") if s.get(k)},
               "recorded": datetime.now(timezone.utc).isoformat()[:10]}
        if key not in hist:
            added += 1
            hist[key] = rec
        else:   # keep the first recording date, refresh parsed fields (parser improvements)
            hist[key] = {**rec, "recorded": hist[key].get("recorded", rec["recorded"])}
    HISTORY_PATH.parent.mkdir(parents=True, exist_ok=True)
    HISTORY_PATH.write_text(json.dumps(hist, indent=1, default=str))
    return added


def predictive_test() -> dict:
    """Can cost margin predict returns? Needs cost margins at several past dates per company."""
    hist = _load_history()
    per_ticker = {}
    for r in hist.values():
        if r.get("cost_margin_at_record") is not None:
            per_ticker.setdefault(r["ticker"], set()).add(r["filed"])
    dates = sorted({d for s in per_ticker.values() for d in s})
    ready = len(dates) >= 8 and sum(len(s) >= 4 for s in per_ticker.values()) >= 10
    return {"ready": ready, "filing_dates_stored": len(dates), "companies_with_history": len(per_ticker),
            "result": None,
            "note": ("Not testable yet: historical unit costs exist only from the latest filing of each company "
                     f"({len(dates)} filing date(s) stored). Each refresh now appends costs per filing to "
                     "costs_history.json; once ~2 years of quarterly filings are stored, the cost-margin ranking "
                     "can be compared with later share-price returns. No claim of predictive power is made.")
            if not ready else "Enough history stored — run the cross-sectional test."}


if __name__ == "__main__":
    u = compute_universe()
    n = record_history(u)
    print(f"{'ticker':6} {'comm':8} {'status':14} {'cost':>10} {'unit':7} {'margin':>7} {'Q':>2}  basis / period")
    for r in u["rows"]:
        c = r.get("cost")
        print(f"{r['ticker']:6} {str(r.get('commodity')):8} {r.get('status', ''):14} "
              f"{(f'{c:,.2f}' if c is not None else '-'):>10} {str(r.get('unit') or ''):7} "
              f"{(f'{r['cost_margin']*100:.0f}%' if r.get('cost_margin') is not None else '-'):>7} "
              f"{str(r.get('cost_quartile') or '-'):>2}  {(r.get('basis') or r.get('reason') or '')[:60]} | {r.get('period') or ''}")
    print(f"history: {n} new record(s) -> {HISTORY_PATH}")
