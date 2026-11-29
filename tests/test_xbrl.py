"""Unit tests for XBRL extraction using small synthetic fact sets (no network)."""
from src.xbrl import extract_metric, to_table


def fact(val, start, end, frame=None, form="10-Q", fp="Q1"):
    f = {"val": val, "start": start, "end": end, "form": form, "fp": fp, "filed": end}
    if frame:
        f["frame"] = frame
    return f


def instant(val, end, frame, form="10-K"):
    return {"val": val, "end": end, "form": form, "fp": "FY", "filed": end, "frame": frame}


def test_annual_and_quarterly_frames():
    facts = {"us-gaap": {"Revenues": {"units": {"USD": [
        fact(400, "2024-01-01", "2024-12-31", "CY2024", "10-K", "FY"),
        fact(90, "2024-01-01", "2024-03-31", "CY2024Q1"),
        fact(100, "2024-04-01", "2024-06-30", "CY2024Q2"),
        fact(110, "2024-07-01", "2024-09-30", "CY2024Q3"),
    ]}}}}
    m = extract_metric(facts, "revenue")
    assert m["annual"]["2024"]["value"] == 400
    assert m["quarterly"]["2024Q2"]["value"] == 100
    # Q4 derived as FY minus Q1..Q3
    assert m["quarterly"]["2024Q4"]["value"] == 100
    assert "derived" in m["quarterly"]["2024Q4"]["concept"]


def test_ytd_cash_flow_is_differenced_into_quarters():
    facts = {"us-gaap": {"NetCashProvidedByUsedInOperatingActivities": {"units": {"USD": [
        fact(50, "2025-01-01", "2025-03-31", "CY2025Q1"),
        fact(120, "2025-01-01", "2025-06-30"),   # 6-month YTD, no frame
        fact(200, "2025-01-01", "2025-09-30"),   # 9-month YTD, no frame
    ]}}}}
    q = extract_metric(facts, "operating_cash_flow")["quarterly"]
    assert q["2025Q1"]["value"] == 50
    assert q["2025Q2"]["value"] == 70
    assert q["2025Q3"]["value"] == 80


def test_earlier_concept_wins_and_later_fills_gaps():
    facts = {"us-gaap": {
        "Revenues": {"units": {"USD": [fact(10, "2023-01-01", "2023-12-31", "CY2023", "10-K", "FY")]}},
        "RevenueFromContractWithCustomerExcludingAssessedTax": {"units": {"USD": [
            fact(999, "2023-01-01", "2023-12-31", "CY2023", "10-K", "FY"),
            fact(20, "2024-01-01", "2024-12-31", "CY2024", "10-K", "FY"),
        ]}},
    }}
    a = extract_metric(facts, "revenue")["annual"]
    assert a["2023"]["value"] == 10
    assert a["2024"]["value"] == 20


def test_never_mixes_currencies():
    facts = {"ifrs-full": {
        "Revenue": {"units": {"CAD": [fact(10, "2023-01-01", "2023-12-31", "CY2023", "40-F", "FY")]}},
        "RevenueFromContractsWithCustomers": {"units": {"USD": [
            fact(7, "2024-01-01", "2024-12-31", "CY2024", "40-F", "FY")]}},
    }}
    m = extract_metric(facts, "revenue")
    assert m["unit"] == "CAD"
    assert "2024" not in m["annual"]


def test_to_table_derives_fcf_net_debt_and_ebitda():
    fin = {"metrics": {
        "operating_cash_flow": {"annual": {"2024": {"value": 100}}, "quarterly": {}},
        "capex": {"annual": {"2024": {"value": 40}}, "quarterly": {}},
        "operating_income": {"annual": {"2024": {"value": 60}}, "quarterly": {}},
        "dna": {"annual": {"2024": {"value": 20}}, "quarterly": {}},
        "debt_long_term": {"annual": {"2024": {"value": 300}}, "quarterly": {}},
        "cash": {"annual": {"2024": {"value": 50}}, "quarterly": {}},
    }}
    row = to_table(fin)["2024"]
    assert row["free_cash_flow"] == 60
    assert row["ebitda"] == 80
    assert row["net_debt"] == 250


def test_balance_sheet_instant():
    facts = {"us-gaap": {"Assets": {"units": {"USD": [instant(500, "2024-12-31", "CY2024Q4I")]}}}}
    m = extract_metric(facts, "total_assets")
    assert m["annual"]["2024"]["value"] == 500
    assert m["quarterly"]["2024Q4"]["value"] == 500
