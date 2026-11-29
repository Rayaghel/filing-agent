from src import holdings as h

H = {"id": "x", "ticker": "AAA", "buy_date": "2026-01-15", "price": 10.0, "shares": 5.0}


def test_hold_when_flagged_and_nothing_wrong():
    row = {"quality": 70, "value": 65, "opportunity": True, "cycle_premium": 0.1}
    s = h.signals(H, {"flags": [], "latest_filing": {"filed": "2025-11-01"}}, row)
    assert s["status"] == "hold" and not s["sell"] and not s["review"]


def test_sell_when_flag_lost_and_when_expensive():
    row = {"quality": 70, "value": 35, "opportunity": False, "cycle_premium": 0.6}
    s = h.signals(H, {"flags": []}, row)
    assert s["status"] == "sell"
    assert {r["rule"] for r in s["sell"]} == {"flag_lost", "expensive"}
    assert s["warnings"][0]["rule"] == "cycle"


def test_review_on_thesis_break_with_evidence_and_new_filing():
    row = {"quality": 70, "value": 65, "opportunity": True}
    company = {"flags": [], "latest_filing": {"form": "10-Q", "filed": "2026-05-01"},
               "llm": {"filing": {"form": "10-Q", "filed": "2026-05-01"},
                       "summary": {"thesis_risks": {"guidance_cut": "true", "large_impairment": False,
                                                    "evidence": ["we now expect 2026 production of..."]}}}}
    s = h.signals(H, company, row)
    assert s["status"] == "review"
    rules = {r["rule"] for r in s["review"]}
    assert rules == {"thesis", "new_filing"}
    assert "Guidance cut" in s["review"][0]["text"] and s["review"][0]["evidence"]


def test_add_and_remove(tmp_path, monkeypatch):
    monkeypatch.setattr(h, "FILE", tmp_path / "holdings.json")
    item = h.add("fcx", "2026-03-02", 40.5, 10)
    assert item["ticker"] == "FCX" and len(h.load()) == 1
    assert h.remove(item["id"]) and h.load() == []
    import pytest
    with pytest.raises(ValueError):
        h.add("FCX", "2026-03-02", -1, 10)


def test_scheduler_rebuilds_when_data_version_changes(tmp_path, monkeypatch):
    import json
    from src import pipeline, scheduler
    monkeypatch.setattr(scheduler, "PROCESSED_DIR", tmp_path)
    assert scheduler._data_outdated()                       # no data yet
    (tmp_path / "screener.json").write_text(json.dumps({"data_version": pipeline.DATA_VERSION - 1}))
    assert scheduler._data_outdated()                       # built by older code
    (tmp_path / "screener.json").write_text(json.dumps({"data_version": pipeline.DATA_VERSION}))
    assert not scheduler._data_outdated()
