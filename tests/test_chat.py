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


def test_tool_loop_fetches_other_company(monkeypatch):
    """The model asks for FCX via a tool call; the loop must run it and return the final reply."""
    import src.chat as chat
    calls = []

    def fake_chat_message(convo, model, tools=None):
        calls.append(convo[-1])
        if len(calls) == 1:
            return {"content": "", "tool_calls": [{"id": "1", "type": "function",
                    "function": {"name": "get_company", "arguments": '{"ticker": "fcx"}'}}]}
        assert convo[-1]["role"] == "tool" and '"FCX"' in convo[-1]["content"]
        return {"content": "done"}

    monkeypatch.setattr(chat, "fact_sheet", lambda t: {"company": {"ticker": t}})
    monkeypatch.setattr(chat, "universe_table", lambda: [])
    monkeypatch.setattr(chat.llm, "chat_message", fake_chat_message)
    r = chat.answer("TECK", [{"role": "user", "content": "compare with FCX"}])
    assert r["reply"] == "done"
    assert r["sources"] == [{"tool": "get_company", "arg": "fcx", "ok": True}]
