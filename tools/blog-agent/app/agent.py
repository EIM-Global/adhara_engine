"""The writer agent: a tool-use loop over the model backend.

Each chat message runs: model turn → client tools → model turn … until the model
ends its turn. Every step is yielded as a small event dict, which the REST API
streams to the browser (SSE) and the MCP server collects into one result."""
from __future__ import annotations

import json
import threading
from typing import Any, Callable, Generator

from .config import Settings
from .kb import KnowledgeBase
from .prompts import build_system_prompt
from .publishers import PublishError, get_publisher
from .store import Store

Event = dict[str, Any]


class AgentError(Exception):
    pass


class Busy(AgentError):
    pass


# ── tool definitions ───────────────────────────────────────────────────
def _tool(name: str, description: str, props: dict, required: list[str]) -> dict:
    return {"name": name, "description": description, "eager_input_streaming": True,
            "input_schema": {"type": "object", "properties": props, "required": required,
                             "additionalProperties": False}}


SEARCH_KB = _tool(
    "search_knowledge_base",
    "Search the brand's knowledge base (product docs, positioning, past posts, notes). "
    "Returns the best-matching passages with document ids. Search before writing and "
    "whenever you need a fact about the brand or its products.",
    {"query": {"type": "string", "description": "Keywords or a question."},
     "limit": {"type": "integer", "description": "Max results (1-10, default 5)."}},
    ["query"])

READ_KB = _tool(
    "read_knowledge_document",
    "Read a knowledge base document in full, by the id a search returned.",
    {"id": {"type": "string"}}, ["id"])

SAVE_DRAFT = _tool(
    "save_draft",
    "Save a complete blog post draft so the editor can review it. Pass draft_id to "
    "update an existing draft (a revision) instead of creating a new one. Returns the "
    "draft_id.",
    {"draft_id": {"type": "string", "description": "Existing draft to update."},
     "title": {"type": "string"},
     "slug": {"type": "string", "description": "URL slug; derived from the title if omitted."},
     "excerpt": {"type": "string", "description": "One or two sentences for listings."},
     "meta_description": {"type": "string", "description": "Under 160 characters."},
     "tags": {"type": "array", "items": {"type": "string"}},
     "author": {"type": "string", "description": "Byline."},
     "body_markdown": {"type": "string", "description": "The full post body in Markdown, without the title."},
     "sources": {"type": "array", "items": {"type": "string"},
                 "description": "Knowledge base titles or URLs relied on."}},
    ["title", "body_markdown", "excerpt", "meta_description"])

PUBLISH_DRAFT = _tool(
    "publish_draft",
    "Publish a saved draft to the website. Only when the editor has approved it or "
    "explicitly asked for it to be published.",
    {"draft_id": {"type": "string"}}, ["draft_id"])

_TYPES = {"string": str, "integer": int, "boolean": bool, "array": list, "object": dict}


def validate(tool: dict, data: Any) -> str | None:
    """Minimal JSON-schema check; streamed tool inputs must be checked before use."""
    if not isinstance(data, dict):
        return "input must be an object"
    schema = tool["input_schema"]
    for key in schema["required"]:
        if key not in data or data[key] in (None, ""):
            return f"missing required field '{key}'"
    for key, val in data.items():
        spec = schema["properties"].get(key)
        if spec is None:
            return f"unknown field '{key}'"
        t = _TYPES[spec["type"]]
        if not isinstance(val, t) or (t is int and isinstance(val, bool)):
            return f"field '{key}' must be {spec['type']}"
        if t is list and not all(isinstance(x, str) for x in val):
            return f"field '{key}' must be a list of strings"
    return None


# ── agent ──────────────────────────────────────────────────────────────
class Agent:
    def __init__(self, settings: Settings, store: Store, kb: KnowledgeBase, llm: Any):
        self.s, self.store, self.kb, self.llm = settings, store, kb, llm
        self._locks: dict[str, threading.Lock] = {}
        self._locks_guard = threading.Lock()

    # sessions -----------------------------------------------------------
    def create_session(self, *, title: str = "", brand_voice: str | None = None,
                       writer: str | None = None, brief: dict | None = None,
                       options: dict | None = None) -> dict:
        bv = self.store.get_brand_voice(brand_voice) if brand_voice else None
        wr = self.store.get_writer(writer) if writer else None
        if brand_voice and not bv:
            raise AgentError(f"brand voice '{brand_voice}' not found")
        if writer and not wr:
            raise AgentError(f"writer '{writer}' not found")
        brief = {k: v for k, v in (brief or {}).items() if v}
        opts = {"web_research": self.s.web_research, "auto_publish": self.s.auto_publish_default,
                **{k: v for k, v in (options or {}).items() if v is not None}}
        if self.s.demo_mode:
            opts["web_research"] = False
        system = build_system_prompt(bv, wr, brief, opts["web_research"], opts["auto_publish"])
        title = title or brief.get("topic") or "New post"
        return self.store.create_session(title[:120], bv and bv["id"], wr and wr["id"], brief, opts, system)

    def tools_for(self, session: dict) -> list[dict]:
        tools = [SEARCH_KB, READ_KB, SAVE_DRAFT]
        if session["options"].get("auto_publish"):
            tools.append(PUBLISH_DRAFT)
        if session["options"].get("web_research") and not self.s.demo_mode:
            web = {"type": "web_search_20260318", "name": "web_search",
                   "max_uses": self.s.web_search_max_uses}
            if self.s.allowed_domains:
                web["allowed_domains"] = self.s.allowed_domains
            tools.append(web)
        return tools

    def _lock(self, sid: str) -> threading.Lock:
        with self._locks_guard:
            return self._locks.setdefault(sid, threading.Lock())

    # chat ---------------------------------------------------------------
    def chat(self, session_id: str, text: str) -> Generator[Event, None, None]:
        session = self.store.get_session(session_id)
        if not session:
            raise AgentError("session not found")
        lock = self._lock(session_id)
        if not lock.acquire(blocking=False):
            raise Busy("this session is already writing; wait for it to finish")
        try:
            yield from self._chat(session, text)
        finally:
            lock.release()

    def _chat(self, session: dict, text: str) -> Generator[Event, None, None]:
        messages: list = session["messages"]
        transcript: list = session["transcript"]
        messages.append({"role": "user", "content": [{"type": "text", "text": text}]})
        transcript.append({"role": "user", "text": text})
        reply = {"role": "assistant", "text": "", "activity": [], "drafts": []}
        transcript.append(reply)
        tools = self.tools_for(session)
        tool_index = {t["name"]: t for t in tools if "input_schema" in t}

        def save():
            self.store.save_session_state(session["id"], messages, transcript)

        try:
            for _turn in range(self.s.max_turns):
                result = yield from self._forward(
                    self.llm.run_turn(system=session["system_prompt"], messages=messages, tools=tools), reply)
                messages.append({"role": "assistant", "content": result.content})
                yield from self._research_events(result.content, reply)
                if result.usage:
                    yield {"type": "usage", **result.usage}

                if result.stop_reason == "pause_turn":  # server tool paused: resume as-is
                    save()
                    continue
                if result.stop_reason == "refusal":
                    yield self._note(reply, "error", "The model declined to continue with this request.")
                    break
                calls = [b for b in result.content if b.get("type") == "tool_use"]
                if result.stop_reason == "max_tokens" and not calls:
                    yield self._note(reply, "notice", "Stopped at the output limit; ask me to continue.")
                    break
                if not calls:
                    break  # end_turn
                results = []
                for call in calls:
                    if result.stop_reason == "max_tokens" and call is calls[-1]:
                        out, err = {"error": "Your output hit the token limit before this tool call "
                                             "finished. Retry with a shorter input."}, True
                    else:
                        out, err = yield from self._run_tool(session, tool_index, call, reply)
                    results.append({"type": "tool_result", "tool_use_id": call["id"],
                                    "content": json.dumps(out), **({"is_error": True} if err else {})})
                messages.append({"role": "user", "content": results})
                save()
            else:
                yield self._note(reply, "notice", "Stopped after the maximum number of steps.")
        except Exception as e:  # surface API/config errors to the editor, keep history valid
            _drop_dangling(messages)
            yield self._note(reply, "error", _describe_error(e))
        finally:
            save()
        yield {"type": "done", "session_id": session["id"], "drafts": reply["drafts"]}

    def _forward(self, gen, reply: dict):
        """Relay a backend's streaming events and return its TurnResult."""
        while True:
            try:
                ev = next(gen)
            except StopIteration as stop:
                return stop.value
            if ev["type"] == "text":
                reply["text"] += ev["text"]
            elif ev["type"] == "notice":
                reply["activity"].append({"kind": "notice", "text": ev["text"]})
            yield ev

    def _research_events(self, content: list, reply: dict) -> Generator[Event, None, None]:
        for b in content:
            if b.get("type") == "server_tool_use" and b.get("name") == "web_search":
                q = (b.get("input") or {}).get("query", "")
                reply["activity"].append({"kind": "web_search", "text": q})
                yield {"type": "research", "query": q}
            elif b.get("type") == "web_search_tool_result":
                c = b.get("content")
                if isinstance(c, list):
                    found = [{"title": r.get("title"), "url": r.get("url")} for r in c
                             if r.get("type") == "web_search_result"][:6]
                    yield {"type": "research_results", "results": found}

    def _note(self, reply: dict, kind: str, text: str) -> Event:
        reply["activity"].append({"kind": kind, "text": text})
        return {"type": kind, "text": text}

    def _run_tool(self, session: dict, index: dict, call: dict, reply: dict):
        name, data = call["name"], call.get("input")
        tool = index.get(name)
        if not tool:
            return {"error": f"unknown tool {name}"}, True
        problem = validate(tool, data)
        if problem:
            return {"error": f"invalid input: {problem}. Re-send the complete call."}, True
        yield {"type": "tool", "name": name, "input": _preview(name, data)}
        try:
            if name == "search_knowledge_base":
                hits = self.kb.search(data["query"], max(1, min(int(data.get("limit", 5)), 10)))
                reply["activity"].append({"kind": "kb_search", "text": data["query"]})
                yield {"type": "kb_results", "query": data["query"],
                       "results": [{"id": h.get("id"), "title": h.get("title")} for h in hits if "id" in h]}
                return hits, False
            if name == "read_knowledge_document":
                doc = self.kb.read(data["id"])
                if not doc:
                    return {"error": f"no document with id {data['id']}"}, True
                reply["activity"].append({"kind": "kb_read", "text": doc["title"]})
                return doc, False
            if name == "save_draft":
                fields = dict(data)
                did = fields.pop("draft_id", None)
                if did and not self.store.get_draft(did):
                    return {"error": f"no draft with id {did}; omit draft_id to create one"}, True
                draft = self.store.save_draft(session["id"], fields, did)
                if draft["id"] not in reply["drafts"]:
                    reply["drafts"].append(draft["id"])
                reply["activity"].append({"kind": "draft", "text": f"{draft['title']} (rev {draft['revision']})"})
                yield {"type": "draft", "draft": draft}
                return {"draft_id": draft["id"], "revision": draft["revision"], "status": draft["status"],
                        "words": len(draft.get("body_markdown", "").split())}, False
            if name == "publish_draft":
                draft = self.publish(data["draft_id"])
                reply["activity"].append({"kind": "published", "text": draft.get("published_url") or draft["title"]})
                yield {"type": "published", "draft": draft}
                return {"published": True, "url": draft.get("published_url")}, False
        except (PublishError, AgentError) as e:
            return {"error": str(e)}, True
        return {"error": "unhandled tool"}, True

    # publishing ---------------------------------------------------------
    def publish(self, draft_id: str) -> dict:
        draft = self.store.get_draft(draft_id)
        if not draft:
            raise AgentError(f"draft {draft_id} not found")
        result = get_publisher(self.s).publish(draft)
        return self.store.mark_published(draft_id, result.get("url"), result)

    # one shot -----------------------------------------------------------
    def generate(self, *, brief: dict, brand_voice: str | None = None, writer: str | None = None,
                 instructions: str = "", publish: bool = False, web_research: bool | None = None,
                 on_event: Callable[[Event], None] | None = None) -> dict:
        """Write a post from a brief without a conversation (API, MCP, automations)."""
        session = self.create_session(brand_voice=brand_voice, writer=writer, brief=brief,
                                      options={"web_research": web_research, "auto_publish": False})
        ask = instructions or "Write the blog post described in the brief."
        ask += " Save it as a draft when it's complete."
        text, drafts, errors = "", [], []
        for ev in self.chat(session["id"], ask):
            if on_event:
                on_event(ev)
            if ev["type"] == "text":
                text += ev["text"]
            elif ev["type"] == "error":
                errors.append(ev["text"])
            elif ev["type"] == "done":
                drafts = ev["drafts"]
        draft = self.store.get_draft(drafts[-1]) if drafts else None
        if draft and publish:
            try:
                draft = self.publish(draft["id"])
            except PublishError as e:
                errors.append(f"publish failed: {e}")
        return {"session_id": session["id"], "draft": draft, "message": text.strip(), "errors": errors}

    def revise(self, draft_id: str, instructions: str) -> dict:
        draft = self.store.get_draft(draft_id)
        if not draft:
            raise AgentError(f"draft {draft_id} not found")
        if not draft.get("session_id") or not self.store.get_session(draft["session_id"], full=False):
            raise AgentError("this draft has no writing session to continue")
        text, errors = "", []
        ask = f"Revise draft {draft_id}: {instructions}\nSave the revision with draft_id {draft_id}."
        for ev in self.chat(draft["session_id"], ask):
            if ev["type"] == "text":
                text += ev["text"]
            elif ev["type"] == "error":
                errors.append(ev["text"])
        return {"draft": self.store.get_draft(draft_id), "message": text.strip(), "errors": errors}


def _preview(name: str, data: dict) -> dict:
    if name == "save_draft":
        return {"title": data.get("title"), "draft_id": data.get("draft_id")}
    return data


def _drop_dangling(messages: list) -> None:
    """After a failure, make sure history ends in a state the API will accept again:
    drop a trailing assistant turn whose tool calls never got results."""
    while messages and messages[-1]["role"] == "assistant" and any(
            b.get("type") == "tool_use" for b in messages[-1]["content"]):
        messages.pop()


def _describe_error(e: Exception) -> str:
    try:
        import anthropic
        if isinstance(e, anthropic.AuthenticationError):
            return "The Anthropic API key was rejected. Check ANTHROPIC_API_KEY."
        if isinstance(e, anthropic.RateLimitError):
            return "Rate limited by the Anthropic API; try again in a minute."
        if isinstance(e, anthropic.APIStatusError):
            return f"Model API error {e.status_code}: {getattr(e, 'message', e)}"
        if isinstance(e, anthropic.APIConnectionError):
            return "Couldn't reach the Anthropic API."
    except ImportError:
        pass
    return f"{type(e).__name__}: {e}"
