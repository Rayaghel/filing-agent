import json

from src import documents as D


def _store(tmp_path, monkeypatch):
    monkeypatch.setattr(D, "DOCS", tmp_path)
    D._INDEX.clear()
    docs = [
        {"accession": "a1", "form": "6-K", "filed": "2026-11-05", "report_date": "", "items": "", "url": "u1",
         "title": "Q3 results", "chars": 0,
         "chunks": [{"heading": "Gibraltar", "text": "Mill throughput was reduced by heavy snow and freezing "
                     "temperatures in the quarter, lowering copper production."},
                    {"heading": "Outlook", "text": "A planned mill maintenance shutdown is scheduled for Q1 2027."}],
         "digest": {"events": [
             {"event": "Snow reduced mill throughput", "type": "weather", "timing": "past", "when": "Q3",
              "site": "Gibraltar", "impact": "lower production", "quote": "heavy snow", "quote_verified": True},
             {"event": "Planned mill maintenance shutdown", "type": "maintenance", "timing": "upcoming",
              "when": "Q1 2027", "site": None, "impact": None, "quote": "planned mill maintenance shutdown",
              "quote_verified": True}]}},
        {"accession": "a2", "form": "6-K", "filed": "2026-11-05", "report_date": "", "items": "", "url": "u2",
         "title": "MD&A", "chars": 0,
         "chunks": [{"heading": "", "text": "Dividend policy and share buyback programme were unchanged this period."}],
         "digest": {"events": [  # duplicate of the snow event, from the MD&A filed the same day
             {"event": "Snow reduced mill throughput", "type": "weather", "timing": "past", "when": None,
              "site": None, "impact": None, "quote": "heavy snow", "quote_verified": True}]}},
    ]
    d = tmp_path / "TGB"
    d.mkdir()
    for doc in docs:
        (d / f"{doc['accession']}.json").write_text(json.dumps(doc))
    (d / "manifest.json").write_text(json.dumps([{k: doc[k] for k in ("accession", "form", "filed", "url", "title")}
                                                 for doc in docs]))


def test_search_ranks_relevant_passage_first(tmp_path, monkeypatch):
    _store(tmp_path, monkeypatch)
    hits = D.search("TGB", "snow impact on mill")
    assert hits and "snow" in hits[0]["text"]
    assert D.search("TGB", "zzzz") == []


def test_timeline_upcoming_first_and_deduplicated(tmp_path, monkeypatch):
    _store(tmp_path, monkeypatch)
    tl = D.timeline("TGB")
    assert tl[0]["timing"] == "upcoming"
    assert sum(e["type"] == "weather" for e in tl) == 1


def test_chunk_text_keeps_headings():
    text = "Operations Review\n\n" + ("Copper production rose on higher grades. " * 20) + "\n\nOutlook\n\nGuidance unchanged for 2027 production."
    chunks = D.chunk_text(text)
    assert chunks[0]["heading"] == "Operations Review"
    assert any(c["heading"] == "Outlook" for c in chunks)
