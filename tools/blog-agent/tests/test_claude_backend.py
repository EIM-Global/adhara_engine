"""ClaudeLLM against a mocked Messages API stream: checks the request we send and
that streamed tool calls come back as re-sendable content blocks."""
import json

import pytest

httpx2 = pytest.importorskip("httpx2")


def sse(events):
    return "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events)


def stream_for(blocks_events, stop_reason):
    evs = [{"type": "message_start", "message": {"id": "msg_1", "type": "message", "role": "assistant",
            "model": "claude-opus-5-5", "content": [], "stop_reason": None, "stop_sequence": None,
            "usage": {"input_tokens": 10, "output_tokens": 0}}}]
    evs += blocks_events
    evs += [{"type": "message_delta", "delta": {"stop_reason": stop_reason, "stop_sequence": None},
             "usage": {"output_tokens": 20}}, {"type": "message_stop"}]
    return sse(evs)


def test_claude_backend_request_and_tool_roundtrip(make_client, monkeypatch):
    import anthropic

    from app.llm import ClaudeLLM

    requests = []
    responses = [
        stream_for([
            {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
            {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "Looking."}},
            {"type": "content_block_stop", "index": 0},
            {"type": "content_block_start", "index": 1, "content_block": {"type": "tool_use", "id": "toolu_1",
                                                                          "name": "search_knowledge_base", "input": {}}},
            {"type": "content_block_delta", "index": 1, "delta": {"type": "input_json_delta", "partial_json": "{\"query\": \"roll"}},
            {"type": "content_block_delta", "index": 1, "delta": {"type": "input_json_delta", "partial_json": "back\"}"}},
            {"type": "content_block_stop", "index": 1},
        ], "tool_use"),
        stream_for([
            {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
            {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "Done."}},
            {"type": "content_block_stop", "index": 0},
        ], "end_turn"),
    ]

    def handler(request):
        requests.append(json.loads(request.content))
        return httpx2.Response(200, headers={"content-type": "text/event-stream"}, text=responses.pop(0))

    c = make_client()
    llm = ClaudeLLM.__new__(ClaudeLLM)
    llm.anthropic, llm.s = anthropic, c.settings
    llm.client = anthropic.Anthropic(api_key="test", http_client=httpx2.Client(transport=httpx2.MockTransport(handler)))
    c.app.state.agent.llm = llm

    s = c.post("/api/sessions", json={"brief": {"topic": "Rollbacks"}}).json()
    with c.stream("POST", f"/api/sessions/{s['id']}/messages", json={"text": "go"}) as r:
        body = "".join(r.iter_text())
    assert "event: kb_results" in body and "event: done" in body and "event: error" not in body

    first, second = requests
    assert first["model"] == "claude-opus-5-5" and first["stream"] is True
    assert first["output_config"] == {"effort": c.settings.effort}
    assert first["cache_control"] == {"type": "ephemeral"}
    assert "thinking" not in first
    assert all(t.get("eager_input_streaming") for t in first["tools"])
    assistant = second["messages"][1]
    assert assistant["role"] == "assistant"
    assert assistant["content"][1] == {"type": "tool_use", "id": "toolu_1", "name": "search_knowledge_base",
                                       "input": {"query": "rollback"}}
    assert second["messages"][2]["content"][0]["tool_use_id"] == "toolu_1"
