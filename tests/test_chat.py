from src.chat import score_breakdown


def test_score_breakdown_quality_points_and_rank():
    rows = [
        {"ticker": "A", "score": 80, "quality": 90, "value": 70, "opportunity": True,
         "score_components": {"normalised_net_debt_to_ebitda": 1.0, "ebitda_margin": 0.6},
         "value_components": {"normalised_ev_ebitda": 80, "forward_ev_ebitda": 60, "normalised_fcf_yield": None,
                              "vs_own_history": 50}},
        {"ticker": "B", "score": 20, "quality": 17, "value": 23, "opportunity": False,
         "score_components": {"normalised_net_debt_to_ebitda": 0.0, "ebitda_margin": 0.4},
         "value_components": {"normalised_ev_ebitda": 10, "forward_ev_ebitda": 40, "normalised_fcf_yield": 20,
                              "vs_own_history": None}},
    ]
    b = score_breakdown("B", {"rows": rows})
    assert b["rank_by_combined"] == 2 and b["out_of"] == 2
    q = [c["points_contributed"] for c in b["quality_components"] if c["points_contributed"] is not None]
    # weights 0.30 and 0.20 rescaled: 0*60 + 0.4*40 = 16
    assert abs(sum(q) - 16) < 0.2
    v = [c["points_contributed"] for c in b["value_components"] if c["points_contributed"] is not None]
    # (0.35*10 + 0.25*40 + 0.25*20) / 0.85 = 21.8
    assert abs(sum(v) - 21.8) < 0.3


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
