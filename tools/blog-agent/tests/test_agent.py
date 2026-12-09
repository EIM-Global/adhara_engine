import json

import httpx

DRAFT = {"title": "Boring deploys", "excerpt": "Why boring is good.", "meta_description": "Deploys you forget about.",
         "body_markdown": "## Intro\n\nDeploys should be boring.", "tags": ["deploys"], "author": "Sam"}


def tool(name, inp, i="t1"):
    return {"type": "tool_use", "id": i, "name": name, "input": inp}


def chat(c, sid, text):
    with c.stream("POST", f"/api/sessions/{sid}/messages", json={"text": text}) as r:
        assert r.status_code == 200
        body = "".join(r.iter_text())
    return [json.loads(line[6:]) for line in body.splitlines() if line.startswith("data: ")]


def setup_profiles(c):
    c.post("/api/brand-voices", json={"name": "Adhara", "tone": "plain", "dont": ["hype"]})
    c.post("/api/writers", json={"name": "Sam Rivera", "byline": "Sam R."})
    c.post("/api/kb/documents", json={"title": "Rollback", "text": "One-click rollback restores image and config."})


def test_full_loop_writes_draft_and_prompt_carries_voice(make_client):
    c = make_client([
        [{"type": "text", "text": "Researching."}, tool("search_knowledge_base", {"query": "rollback"})],
        [tool("save_draft", DRAFT, "t2")],
        [{"type": "text", "text": "Saved."}],
    ])
    setup_profiles(c)
    s = c.post("/api/sessions", json={"brand_voice": "Adhara", "writer": "Sam Rivera",
                                      "brief": {"topic": "Rollbacks", "cta": "Try it"}}).json()
    events = chat(c, s["id"], "Write it")
    types = [e["type"] for e in events]
    assert types[-1] == "done" and "draft" in types and "kb_results" in types
    assert events[-1]["drafts"]
    system = c.llm.calls[0]["system"]
    assert "Brand voice: Adhara" in system and "hype" in system and "Sam R." in system and "Topic: Rollbacks" in system
    # the search result went back to the model as a tool_result
    sent = c.llm.calls[1]["messages"][-1]["content"][0]
    assert sent["type"] == "tool_result" and "Rollback" in sent["content"]
    # publish_draft is not offered unless auto_publish is on
    assert "publish_draft" not in c.llm.calls[0]["tools"]
    d = c.get("/api/drafts").json()[0]
    assert d["title"] == "Boring deploys" and d["session_id"] == s["id"]
    tr = c.get(f"/api/sessions/{s['id']}").json()["transcript"]
    assert tr[0]["role"] == "user" and tr[1]["text"] == "Researching.Saved."


def test_revision_updates_same_draft(make_client):
    c = make_client([[tool("save_draft", DRAFT)], [{"type": "text", "text": "ok"}]])
    s = c.post("/api/sessions", json={}).json()
    chat(c, s["id"], "write")
    did = c.get("/api/drafts").json()[0]["id"]
    c.llm.turns += [[tool("save_draft", {**DRAFT, "draft_id": did, "title": "Boring deploys, v2"}, "t9")],
                    [{"type": "text", "text": "revised"}]]
    chat(c, s["id"], "shorter")
    drafts = c.get("/api/drafts").json()
    assert len(drafts) == 1 and drafts[0]["revision"] == 2 and drafts[0]["title"] == "Boring deploys, v2"


def test_invalid_tool_input_returns_error_to_model(make_client):
    c = make_client([[tool("save_draft", {"title": "x"})], [{"type": "text", "text": "fixed"}]])
    s = c.post("/api/sessions", json={}).json()
    chat(c, s["id"], "write")
    result = c.llm.calls[1]["messages"][-1]["content"][0]
    assert result["is_error"] and "missing required field" in result["content"]
    assert c.get("/api/drafts").json() == []


def test_pause_turn_resumes_and_refusal_stops(make_client):
    c = make_client([
        ([{"type": "text", "text": "searching"}], "pause_turn"),
        ([{"type": "text", "text": "no"}], "refusal"),
    ])
    s = c.post("/api/sessions", json={}).json()
    events = chat(c, s["id"], "write")
    assert len(c.llm.calls) == 2
    assert c.llm.calls[1]["messages"][-1]["role"] == "assistant"  # resumed with the paused turn
    assert any(e["type"] == "error" for e in events)


def test_max_tokens_with_tool_call_asks_for_retry(make_client):
    c = make_client([([tool("save_draft", DRAFT)], "max_tokens"), [{"type": "text", "text": "ok"}]])
    s = c.post("/api/sessions", json={}).json()
    chat(c, s["id"], "write")
    result = c.llm.calls[1]["messages"][-1]["content"][0]
    assert result["is_error"] and "token limit" in result["content"]
    assert c.get("/api/drafts").json() == []


def test_backend_error_keeps_history_usable(make_client):
    c = make_client([[tool("search_knowledge_base", {"query": "x"})]])  # runs out of turns
    s = c.post("/api/sessions", json={}).json()
    events = chat(c, s["id"], "write")
    assert events[-2]["type"] == "error"
    c.llm.turns.append([{"type": "text", "text": "back"}])
    events = chat(c, s["id"], "again")
    assert events[-1]["type"] == "done"
    msgs = c.llm.calls[-1]["messages"]
    roles = [m["role"] for m in msgs]
    assert all(a != b for a, b in zip(roles, roles[1:])) or roles.count("user") >= 2


def test_auto_publish_tool_and_file_publisher(make_client):
    c = make_client([[tool("save_draft", DRAFT)], [tool("publish_draft", {"draft_id": "PLACEHOLDER"}, "t2")],
                     [{"type": "text", "text": "live"}]])
    s = c.post("/api/sessions", json={"auto_publish": True}).json()
    # patch the placeholder with the real id once the draft exists
    orig = c.llm.run_turn

    def run_turn(**kw):
        for b in (c.llm.turns[0] if c.llm.turns else []):
            if isinstance(b, dict) and b.get("name") == "publish_draft":
                b["input"]["draft_id"] = c.get("/api/drafts").json()[0]["id"]
        return (yield from orig(**kw))
    c.llm.run_turn = run_turn
    events = chat(c, s["id"], "write and publish")
    assert "publish_draft" in c.llm.calls[0]["tools"]
    pub = [e for e in events if e["type"] == "published"]
    assert pub and pub[0]["draft"]["status"] == "published"
    page = c.get(f"/published/{pub[0]['draft']['slug']}")
    assert page.status_code == 200 and "Deploys should be boring" in page.text


def test_webhook_publisher_signs(make_client, monkeypatch):
    seen = {}

    def fake_post(url, content=None, headers=None, timeout=None, **kw):
        seen.update(url=url, body=json.loads(content), headers=headers)
        return httpx.Response(201, json={"id": "p1", "url": "https://blog.example/p1"})
    monkeypatch.setattr(httpx, "post", fake_post)
    c = make_client([[tool("save_draft", DRAFT)], [{"type": "text", "text": "ok"}]], publisher="webhook",
                    webhook_url="https://hook.example/in", webhook_secret="s3cret")
    s = c.post("/api/sessions", json={}).json()
    chat(c, s["id"], "write")
    did = c.get("/api/drafts").json()[0]["id"]
    d = c.post(f"/api/drafts/{did}/publish").json()
    assert d["published_url"] == "https://blog.example/p1"
    assert seen["body"]["content_html"].startswith("<h2>") and seen["body"]["slug"] == "boring-deploys"
    assert seen["headers"]["X-Adhara-Signature"].startswith("sha256=")


def test_adhara_web_publisher_creates_then_updates(make_client, monkeypatch):
    calls = []

    def fake(method):
        def f(url, json=None, headers=None, timeout=None):
            calls.append((method, url, headers))
            return httpx.Response(200, json={"post": {"id": "42", "url": "https://adharaweb.com/blog/x"}})
        return f
    monkeypatch.setattr(httpx, "post", fake("POST"))
    monkeypatch.setattr(httpx, "put", fake("PUT"))
    c = make_client([[tool("save_draft", DRAFT)], [{"type": "text", "text": "ok"}]], publisher="adhara_web",
                    adhara_api_url="https://api.adharaweb.test", adhara_api_key="k", adhara_workspace_id="ws1")
    s = c.post("/api/sessions", json={}).json()
    chat(c, s["id"], "write")
    did = c.get("/api/drafts").json()[0]["id"]
    c.post(f"/api/drafts/{did}/publish")
    c.patch(f"/api/drafts/{did}", json={"title": "New title"})
    assert c.get(f"/api/drafts/{did}").json()["status"] == "changed"
    c.post(f"/api/drafts/{did}/publish")
    assert calls[0][0] == "POST" and calls[0][1] == "https://api.adharaweb.test/api/v1/blog/posts"
    assert calls[1][0] == "PUT" and calls[1][1].endswith("/posts/42")
    assert calls[0][2]["Authorization"] == "Bearer k" and calls[0][2]["X-Workspace-Id"] == "ws1"


def test_publish_error_is_502(make_client):
    c = make_client([[tool("save_draft", DRAFT)], [{"type": "text", "text": "ok"}]], publisher="webhook", webhook_url="")
    s = c.post("/api/sessions", json={}).json()
    chat(c, s["id"], "write")
    did = c.get("/api/drafts").json()[0]["id"]
    r = c.post(f"/api/drafts/{did}/publish")
    assert r.status_code == 502 and "PUBLISH_WEBHOOK_URL" in r.json()["detail"]


def test_api_key_required(make_client):
    c = make_client(api_key="secret")
    assert c.get("/health").status_code == 200
    assert c.get("/api/sessions").status_code == 401
    assert c.post("/mcp", json={}).status_code == 401
    assert c.get("/api/sessions", headers={"Authorization": "Bearer secret"}).status_code == 200


def test_kb_search_ranks_relevant_doc(make_client):
    c = make_client()
    c.post("/api/kb/documents", json={"title": "Pricing", "text": "Plans start at a flat monthly fee."})
    c.post("/api/kb/documents", json={"title": "Rollback", "text": "Rollback restores the previous release quickly."})
    hits = c.get("/api/kb/search", params={"q": "how does rollback work"}).json()
    assert hits[0]["title"] == "Rollback"


def test_generate_one_shot_with_demo_llm(make_client):
    from app.llm import DemoLLM
    c = make_client()
    c.app.state.agent.llm = DemoLLM(c.settings)
    c.post("/api/kb/documents", json={"title": "Rollback", "text": "Rollback restores the previous release."})
    r = c.post("/api/generate", json={"brief": {"topic": "Rollback basics"}, "publish": True}).json()
    assert r["errors"] == [] and r["draft"]["status"] == "published" and "Rollback" in r["draft"]["sources"]


def test_unknown_profile_is_400(make_client):
    c = make_client()
    assert c.post("/api/sessions", json={"brand_voice": "nope"}).status_code == 400
