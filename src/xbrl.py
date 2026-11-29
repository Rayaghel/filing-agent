"""Turn raw SEC XBRL company facts into clean, comparable time series.

Deterministic only: every number comes straight from a filed XBRL fact, and
each series remembers which XBRL concept it came from so it can be audited.
Works for US-GAAP filers (10-K/10-Q) and IFRS filers (20-F/40-F).
"""
import re
from collections import defaultdict

from src import edgar

# metric -> ordered candidate concepts per taxonomy. Earlier candidates win
# when two concepts report the same period.
CONCEPTS = {
    "revenue": {
        "us-gaap": ["Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax",
                    "RevenueFromContractWithCustomerIncludingAssessedTax", "SalesRevenueNet",
                    "SalesRevenueGoodsNet"],
        "ifrs-full": ["Revenue", "RevenueFromContractsWithCustomers", "RevenueFromSaleOfGold"],
    },
    "cost_of_sales": {
        "us-gaap": ["CostOfRevenue", "CostOfGoodsAndServicesSold",
                    "CostOfGoodsAndServicesSoldExcludingDepreciationDepletionAndAmortization",
                    "CostOfGoodsAndServiceExcludingDepreciationDepletionAndAmortization",
                    "CostOfGoodsSoldExcludingDepreciationDepletionAndAmortization",
                    "CostOfGoodsSold", "ProductionAndDeliveryCosts"],
        "ifrs-full": ["CostOfSales"],
    },
    "gross_profit": {
        "us-gaap": ["GrossProfit"],
        "ifrs-full": ["GrossProfit"],
    },
    "operating_income": {
        "us-gaap": ["OperatingIncomeLoss"],
        "ifrs-full": ["ProfitLossFromOperatingActivities"],
    },
    "pretax_income": {
        "us-gaap": ["IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",
                    "IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments"],
        "ifrs-full": ["ProfitLossBeforeTax"],
    },
    "interest_expense": {
        "us-gaap": ["InterestExpense", "InterestExpenseNonoperating", "InterestExpenseDebt",
                    "InterestAndDebtExpense"],
        "ifrs-full": ["FinanceCosts", "InterestExpense", "InterestExpenseOnBorrowings"],
    },
    "net_income": {
        "us-gaap": ["NetIncomeLoss", "NetIncomeLossAvailableToCommonStockholdersBasic", "ProfitLoss"],
        "ifrs-full": ["ProfitLossAttributableToOwnersOfParent", "ProfitLoss"],
    },
    "dna": {
        "us-gaap": ["DepreciationDepletionAndAmortization", "DepreciationAmortizationAndAccretionNet",
                    "DepreciationAndAmortization", "CostDepreciationAmortizationAndDepletion",
                    "Depreciation"],
        "ifrs-full": ["DepreciationAndAmortisationExpense", "AdjustmentsForDepreciationAndAmortisationExpense",
                      "DepreciationAmortisationAndImpairmentLossReversalOfImpairmentLossRecognisedInProfitOrLoss",
                      "AdjustmentsForDepreciationExpense"],
    },
    "operating_cash_flow": {
        "us-gaap": ["NetCashProvidedByUsedInOperatingActivities",
                    "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations"],
        "ifrs-full": ["CashFlowsFromUsedInOperatingActivities",
                      "CashFlowsFromUsedInOperatingActivitiesContinuingOperations"],
    },
    "capex": {
        "us-gaap": ["PaymentsToAcquirePropertyPlantAndEquipment", "PaymentsToAcquireProductiveAssets",
                    "PaymentsToAcquireMiningAssets", "PaymentsToAcquireOilAndGasPropertyAndEquipment",
                    "PaymentsToAcquireMineralRights"],
        "ifrs-full": ["PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities",
                      "PurchaseOfPropertyPlantAndEquipment",
                      "PurchaseOfPropertyPlantAndEquipmentIntangibleAssetsOtherThanGoodwillInvestmentPropertyAndOtherNoncurrentAssets",
                      "PurchaseOfMiningAssets",
                      "AdditionsOtherThanThroughBusinessCombinationsPropertyPlantAndEquipment"],
    },
    "dividends_paid": {
        "us-gaap": ["PaymentsOfDividendsCommonStock", "PaymentsOfDividends"],
        "ifrs-full": ["DividendsPaidClassifiedAsFinancingActivities", "DividendsPaid"],
    },
    "eps_diluted": {
        "us-gaap": ["EarningsPerShareDiluted", "EarningsPerShareBasicAndDiluted"],
        "ifrs-full": ["DilutedEarningsLossPerShare", "BasicAndDilutedEarningsLossPerShare"],
    },
    # --- balance sheet (instants) ---
    "total_assets": {"us-gaap": ["Assets"], "ifrs-full": ["Assets"]},
    "total_liabilities": {"us-gaap": ["Liabilities"], "ifrs-full": ["Liabilities"]},
    "current_assets": {"us-gaap": ["AssetsCurrent"], "ifrs-full": ["CurrentAssets"]},
    "current_liabilities": {"us-gaap": ["LiabilitiesCurrent"], "ifrs-full": ["CurrentLiabilities"]},
    "equity": {
        "us-gaap": ["StockholdersEquity", "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"],
        "ifrs-full": ["EquityAttributableToOwnersOfParent", "Equity"],
    },
    "cash": {
        "us-gaap": ["CashAndCashEquivalentsAtCarryingValue", "CashCashEquivalentsAndShortTermInvestments",
                    "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents"],
        "ifrs-full": ["CashAndCashEquivalents"],
    },
    "debt_long_term": {
        "us-gaap": ["LongTermDebtNoncurrent", "LongTermDebtAndCapitalLeaseObligations",
                    "LongTermDebt", "SeniorLongTermNotes", "LongTermNotesPayable",
                    "DebtLongtermAndShorttermCombinedAmount"],
        "ifrs-full": ["NoncurrentPortionOfNoncurrentBorrowings", "LongtermBorrowings",
                      "NoncurrentBorrowings", "Borrowings"],
    },
    "debt_current": {
        "us-gaap": ["LongTermDebtCurrent", "DebtCurrent", "LongTermDebtAndCapitalLeaseObligationsCurrent",
                    "ShortTermBorrowings"],
        "ifrs-full": ["CurrentPortionOfNoncurrentBorrowings", "CurrentBorrowings",
                      "ShorttermBorrowings", "CurrentBorrowingsAndCurrentPortionOfNoncurrentBorrowings"],
    },
    "shares_outstanding": {
        "dei": ["EntityCommonStockSharesOutstanding"],
        "us-gaap": ["CommonStockSharesOutstanding", "WeightedAverageNumberOfDilutedSharesOutstanding"],
        "ifrs-full": ["NumberOfSharesOutstanding", "WeightedAverageShares",
                      "AdjustedWeightedAverageShares"],
    },
}

INSTANT_METRICS = {
    "total_assets", "total_liabilities", "current_assets", "current_liabilities",
    "equity", "cash", "debt_long_term", "debt_current", "shares_outstanding",
}
PER_SHARE = {"eps_diluted"}

ANNUAL_FRAME = re.compile(r"^CY(\d{4})$")
QUARTER_FRAME = re.compile(r"^CY(\d{4})Q([1-4])$")
INSTANT_FRAME = re.compile(r"^CY(\d{4})Q([1-4])I$")


def _pick_unit(units: dict, metric: str) -> str | None:
    if metric == "shares_outstanding":
        return "shares" if "shares" in units else next(iter(units), None)
    if metric in PER_SHARE:
        per = [u for u in units if "/shares" in u]
        return per[0] if per else None
    money = [u for u in units if u.isalpha() and len(u) == 3]
    if "USD" in money:
        return "USD"
    return money[0] if money else None


def _days(fact: dict) -> int | None:
    from datetime import date
    if "start" not in fact:
        return None
    s = date.fromisoformat(fact["start"])
    e = date.fromisoformat(fact["end"])
    return (e - s).days


def extract_metric(facts: dict, metric: str) -> dict:
    """Return {'annual': {...}, 'quarterly': {...}, 'unit', 'concepts'} for one metric.

    Periods are keyed by SEC calendar frame: '2024' or '2024Q3'.
    Each value is {'value', 'end', 'form', 'filed', 'concept'}.
    """
    annual: dict[str, dict] = {}
    quarterly: dict[str, dict] = {}
    used: list[str] = []
    unit_used = None
    is_instant = metric in INSTANT_METRICS
    # cumulative (year-to-date) facts, grouped by (concept, period start)
    cumulative: dict[tuple, dict] = defaultdict(dict)

    for taxonomy, candidates in CONCEPTS[metric].items():
        tax = facts.get(taxonomy, {})
        for concept in candidates:
            if concept not in tax:
                continue
            units = tax[concept]["units"]
            unit = _pick_unit(units, metric)
            if unit is None:
                continue
            if unit_used and unit != unit_used:
                continue  # never mix currencies inside one series
            added = False
            for f in units[unit]:
                if not is_instant and metric not in PER_SHARE:
                    d = _days(f)
                    if d and 80 <= d <= 290 and str(f.get("form", "")).startswith("10-Q"):
                        cumulative[(concept, f["start"])][f["end"]] = (f["val"], f, taxonomy)
                frame = f.get("frame")
                if not frame:
                    continue
                rec = {"value": f["val"], "end": f["end"], "form": f.get("form"),
                       "filed": f.get("filed"), "concept": f"{taxonomy}:{concept}"}
                if is_instant:
                    m = INSTANT_FRAME.match(frame)
                    if not m:
                        continue
                    key = f"{m.group(1)}Q{m.group(2)}"
                    if key not in quarterly:
                        quarterly[key] = rec
                        added = True
                    if m.group(2) == "4" or f.get("fp") == "FY":
                        yk = m.group(1)
                        if yk not in annual and f.get("form", "").startswith(("10-K", "20-F", "40-F")):
                            annual[yk] = rec
                else:
                    if (m := ANNUAL_FRAME.match(frame)):
                        d = _days(f)
                        if d and 350 <= d <= 380 and m.group(1) not in annual:
                            annual[m.group(1)] = rec
                            added = True
                    elif (m := QUARTER_FRAME.match(frame)):
                        d = _days(f)
                        key = f"{m.group(1)}Q{m.group(2)}"
                        if d and 80 <= d <= 100 and key not in quarterly:
                            quarterly[key] = rec
                            added = True
            if added:
                used.append(f"{taxonomy}:{concept}")
                unit_used = unit_used or unit

    # Balance sheet: if no annual 10-K style instant, fall back to Q4 instant.
    if is_instant:
        for k, v in quarterly.items():
            if k.endswith("Q4") and k[:4] not in annual:
                annual[k[:4]] = v

    # Flow metrics: 10-Q cash-flow statements are year-to-date (6 or 9 months).
    # Derive single quarters as differences of consecutive cumulative values.
    if not is_instant and metric not in PER_SHARE:
        from datetime import date as _date
        for (concept, start), by_end in cumulative.items():
            ends = sorted(by_end)
            for prev, cur in zip(ends, ends[1:]):
                gap = (_date.fromisoformat(cur) - _date.fromisoformat(prev)).days
                if not 80 <= gap <= 100:
                    continue
                e = _date.fromisoformat(cur)
                key = f"{e.year}Q{(e.month - 1) // 3 + 1}"
                if key in quarterly:
                    continue
                v_cur, f_cur, tax_name = by_end[cur]
                quarterly[key] = {
                    "value": v_cur - by_end[prev][0], "end": cur, "form": f_cur.get("form"),
                    "filed": f_cur.get("filed"),
                    "concept": f"{tax_name}:{concept} (derived: YTD difference)",
                }

    # Flow metrics: derive missing Q4 = FY - (Q1+Q2+Q3).
    if not is_instant and metric not in PER_SHARE:
        for year, a in annual.items():
            q = [quarterly.get(f"{year}Q{i}") for i in (1, 2, 3)]
            if f"{year}Q4" not in quarterly and all(q):
                quarterly[f"{year}Q4"] = {
                    "value": a["value"] - sum(x["value"] for x in q),
                    "end": a["end"], "form": a["form"], "filed": a["filed"],
                    "concept": a["concept"] + " (derived: FY - Q1..Q3)",
                }

    return {
        "annual": dict(sorted(annual.items())),
        "quarterly": dict(sorted(quarterly.items())),
        "unit": unit_used,
        "concepts": used,
    }


def relevant_facts(raw: dict) -> dict:
    """Keep only the concepts this module reads (much smaller; used by the backtest)."""
    wanted = {(t, c) for spec in CONCEPTS.values() for t, cs in spec.items() for c in cs}
    facts = raw.get("facts", {})
    return {"entityName": raw.get("entityName"),
            "facts": {t: {c: v for c, v in d.items() if (t, c) in wanted} for t, d in facts.items()}}


def filed_before(raw: dict, date: str) -> dict:
    """Point-in-time view: only facts that had been filed on or before `date` (YYYY-MM-DD)."""
    out = {}
    for t, concepts in raw["facts"].items():
        out[t] = {}
        for c, v in concepts.items():
            units = {u: [f for f in fs if f.get("filed", "9999") <= date] for u, fs in v["units"].items()}
            units = {u: fs for u, fs in units.items() if fs}
            if units:
                out[t][c] = {"units": units}
    return {"entityName": raw.get("entityName"), "facts": out}


def company_financials(ticker: str, raw: dict | None = None) -> dict:
    """All standard metrics for a ticker, straight from SEC XBRL (or from `raw` facts if given)."""
    tmap = edgar.ticker_map()
    info = tmap.get(ticker.upper())
    if not info:
        raise ValueError(f"{ticker} is not an SEC filer")
    raw = raw or edgar.get_company_facts(info["cik"])
    facts = raw.get("facts", {})
    metrics = {m: extract_metric(facts, m) for m in CONCEPTS}
    currencies = [m["unit"] for k, m in metrics.items()
                  if m["unit"] and k not in PER_SHARE and k != "shares_outstanding"]
    currency = max(set(currencies), key=currencies.count) if currencies else "USD"
    taxonomy = max(("us-gaap", "ifrs-full"), key=lambda t: len(facts.get(t, {})))
    return {
        "ticker": ticker.upper(),
        "cik": info["cik"],
        "sec_name": raw.get("entityName", info["title"]),
        "taxonomy": taxonomy,
        "currency": currency,
        "metrics": metrics,
    }


def to_table(fin: dict, freq: str = "annual") -> dict[str, dict[str, float]]:
    """{period: {metric: value}} with simple derived metrics added."""
    table: dict[str, dict] = defaultdict(dict)
    for metric, data in fin["metrics"].items():
        for period, rec in data[freq].items():
            table[period][metric] = rec["value"]
    for p, row in table.items():
        rev = row.get("revenue")
        if row.get("gross_profit") is None and rev is not None and row.get("cost_of_sales") is not None:
            row["gross_profit"] = rev - row["cost_of_sales"]
        if row.get("operating_cash_flow") is not None and row.get("capex") is not None:
            row["free_cash_flow"] = row["operating_cash_flow"] - abs(row["capex"])
        debt = (row.get("debt_long_term") or 0) + (row.get("debt_current") or 0)
        if row.get("debt_long_term") is not None or row.get("debt_current") is not None:
            row["total_debt"] = debt
            if row.get("cash") is not None:
                row["net_debt"] = debt - row["cash"]
        ebit = row.get("operating_income")
        if ebit is None and row.get("pretax_income") is not None:
            # Approximation when no operating-profit subtotal is filed.
            ebit = row["pretax_income"] + abs(row.get("interest_expense") or 0)
        if ebit is not None:
            row["ebit"] = ebit
            if row.get("dna") is not None:
                row["ebitda"] = ebit + abs(row["dna"])
    return dict(sorted(table.items()))
