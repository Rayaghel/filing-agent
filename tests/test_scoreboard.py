from datetime import date

from src import scoreboard as sb


def _fc(spot=100.0):
    months = [f"2026-{m:02d}" for m in range(2, 13)] + ["2027-01"]
    return {"spot": spot, "scenarios": {"base": 112.0},
            "models": {"arima": {"months": months, "mean": [spot + i for i in range(1, 13)]},
                       "mean_reversion": {"mean": [spot] * 12}, "futures": {"points": []}}}


def test_log_once_per_day_and_score_after_target_passes(tmp_path, monkeypatch):
    monkeypatch.setattr(sb, "DIR", tmp_path)
    assert sb.log("copper", _fc(), today=date(2025, 1, 15))
    assert not sb.log("copper", _fc(), today=date(2025, 1, 15))      # same day: no duplicate
    hist = {"dates": ["2025-04-01", "2025-07-01", "2026-01-01"], "close": [110.0, 90.0, 120.0]}
    res = sb.score("copper", hist)
    s = res["scores"]
    assert s["no_change"]["3"]["mape"] == abs(100 / 110 - 1)
    assert s["arima"]["3"]["mape"] == abs(103 / 110 - 1)
    assert s["arima"]["3"]["direction_hit_rate"] == 1.0          # predicted up, went up
    assert "12" in s["no_change"]                                 # 2026-01 already passed


def test_ai_pick_added_later_same_day(tmp_path, monkeypatch):
    monkeypatch.setattr(sb, "DIR", tmp_path)
    sb.log("gold", _fc(), today=date(2025, 1, 15))
    sb.log("gold", _fc(), ai={"price": 90.0}, today=date(2025, 1, 15))
    e = sb.load("gold")
    assert len(e) == 1 and abs(e[0]["predictions"]["ai_pick"][12] - 90.0) < 1e-9
