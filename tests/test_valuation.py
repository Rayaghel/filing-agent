from src import valuation as v


def test_normalised_ebitda_falls_when_prices_are_above_long_run():
    flows = {"revenue": 1000.0, "ebitda": 400.0, "free_cash_flow": 200.0}
    views = v.earnings_views(flows, {"gold": 1.0}, {"gold": 4000}, {"gold": 2000}, {"gold": 4000})
    # revenue halves at long-run prices, costs fixed: EBITDA 400 - 500 = -100
    assert views["normalised"]["ebitda"] == -100
    assert views["normalised"]["fcf"] == 200 - 500 * 0.7
    assert views["forward"]["ebitda"] == 400


def test_forward_applies_production_guidance():
    flows = {"revenue": 1000.0, "ebitda": 400.0, "free_cash_flow": 200.0}
    vol, _ = v.production_change({"last_full_year_actual": 100, "guided_full_year": 90, "quote": "q"})
    views = v.earnings_views(flows, {"copper": 1.0}, {"copper": 4}, {"copper": 4}, {"copper": 4.4}, vol)
    assert abs(vol + 0.10) < 1e-9
    assert abs(views["forward"]["ebitda"] - (400 + 100) * 0.9) < 1e-6


def test_production_guidance_ignores_unit_mismatch():
    assert v.production_change({"last_full_year_actual": 3.2, "guided_full_year": 3200})[0] == 0.0


def test_value_score_is_absolute():
    cheap = v.value_score({"normalised": {"ev_to_ebitda": 4, "ebitda": 1, "fcf_yield": 0.12},
                           "forward": {"ev_to_ebitda": 4, "ebitda": 1}}, 0.0)
    dear = v.value_score({"normalised": {"ev_to_ebitda": 30, "ebitda": 1, "fcf_yield": 0.0},
                          "forward": {"ev_to_ebitda": 25, "ebitda": 1}}, 1.0)
    assert cheap["score"] == 100 and dear["score"] < 10


def test_long_run_price_inflation_adjusts():
    hist = {"dates": [f"2020-{m:02d}-01" for m in range(1, 13)] + ["2021-01-01"], "close": [100.0] * 13}
    cpi = {"dates": [f"2020-{m:02d}-01" for m in range(1, 13)] + ["2021-01-01"], "close": [100.0] * 12 + [110.0]}
    lr = v.long_run_price(hist, cpi, "2021-01")
    # 12 months at 100 inflated by 10%, plus the last month at 100 -> (12*110 + 100) / 13
    assert abs(lr - (12 * 110 + 100) / 13) < 1e-6


def test_opportunity_needs_both():
    assert v.opportunity(70, 65) and not v.opportunity(70, 50) and not v.opportunity(None, 90)
