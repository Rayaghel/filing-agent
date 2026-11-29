from src.chat import score_breakdown


def test_score_breakdown_points_sum_to_score_and_rank():
    rows = [
        {"ticker": "A", "score": 80, "score_components": {"net_debt_to_ebitda": 1.0, "ebitda_margin": 0.6},
         "net_debt_to_ebitda": -0.5, "ebitda_margin": 0.5},
        {"ticker": "B", "score": 20, "score_components": {"net_debt_to_ebitda": 0.0, "ebitda_margin": 0.4},
         "net_debt_to_ebitda": 2.0, "ebitda_margin": 0.3},
    ]
    b = score_breakdown("B", {"rows": rows})
    assert b["rank"] == 2 and b["out_of"] == 2
    pts = [c["points_contributed"] for c in b["components"] if c["points_contributed"] is not None]
    # weights 0.20 and 0.15 rescaled: 0*57.1 + 0.4*42.9 = 17.1
    assert abs(sum(pts) - 17.1) < 0.2
    missing = [c for c in b["components"] if c["points_contributed"] is None]
    assert all("missing data" in c["note"] for c in missing)
