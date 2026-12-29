import json

from src import supply


def test_unread_release_is_reported_until_read(tmp_path, monkeypatch):
    ids = tmp_path / "ids.json"
    ids.write_text(json.dumps({"1": "2026-10-23 Monthly Press Release.pdf", "2": "2026-11-23 Monthly Press Release.pdf",
                               "3": "2026-12-23 Monthly Press Release.pdf", "4": "2026-12-24 Other.pdf"}))
    monkeypatch.setattr(supply, "ICSG_IDS", ids)
    recs = [{"id": 2, "released": "2026-11-23"}]         # the older skipped one (1) is not reported
    assert [r["released"] for r in supply.icsg_unread(recs)] == ["2026-12-23"]
    assert supply.icsg_unread(recs + [{"id": 3, "released": "2026-12-23"}]) == []
