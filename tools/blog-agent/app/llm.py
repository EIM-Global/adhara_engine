"""Model backends. Each backend's run_turn() is a generator: it yields UI events while
the turn streams and returns a TurnResult. The agent loop doesn't know which one runs.

- ClaudeLLM:   the real thing (Anthropic Messages API, streaming).
- DemoLLM:     no API key needed; drafts a post from the knowledge base with a template
               so the container can be deployed and tried end to end.
- ScriptedLLM: replays fixed turns, for tests."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Generator, Iterable

from .config import Settings


@dataclass
class TurnResult:
    content: list[dict]
    stop_reason: str
    usage: dict = field(default_factory=dict)


TurnGen = Generator[dict, None, TurnResult]


def _clean(block: Any) -> Any:
    """Drop None fields so blocks round-trip cleanly when re-sent."""
    if isinstance(block, dict):
        return {k: _clean(v) for k, v in block.items() if v is not None}
    if isinstance(block, list):
        return [_clean(v) for v in block]
    return block


class ClaudeLLM:
    def __init__(self, settings: Settings):
        import anthropic  # imported here so tests/demo don't need a key

        self.anthropic = anthropic
        self.client = anthropic.Anthropic(max_retries=3)
        self.s = settings

    def run_turn(self, *, system: str, messages: list, tools: list) -> TurnGen:
        retries = 0
        while True:
            try:
                with self.client.messages.stream(
                    model=self.s.model,
                    max_tokens=self.s.max_tokens,
                    system=system,
                    messages=messages,
                    tools=tools,
                    output_config={"effort": self.s.effort},
                    cache_control={"type": "ephemeral"},
                ) as stream:
                    for ev in stream:
                        if ev.type == "text":
                            yield {"type": "text", "text": ev.text}
                        elif ev.type == "content_block_start":
                            cb = ev.content_block
                            if cb.type == "tool_use":
                                yield {"type": "tool_start", "name": cb.name}
                            elif cb.type == "server_tool_use":
                                yield {"type": "tool_start", "name": cb.name}
                    final = stream.get_final_message()
            except ValueError:
                # A streamed tool input that isn't valid JSON (rare with eager input
                # streaming). Re-issue the turn a couple of times, then give up.
                retries += 1
                if retries > 2:
                    raise
                yield {"type": "notice", "text": "Retrying a garbled tool call…"}
                continue
            u = final.usage
            usage = {"input_tokens": u.input_tokens, "output_tokens": u.output_tokens,
                     "cache_read_input_tokens": getattr(u, "cache_read_input_tokens", None) or 0}
            return TurnResult([_clean(b.to_dict()) for b in final.content],
                              final.stop_reason or "end_turn", usage)


class ScriptedLLM:
    """Replays turns given as lists of content blocks (or (blocks, stop_reason))."""

    def __init__(self, turns: Iterable[Any]):
        self.turns = list(turns)
        self.calls: list[dict] = []

    def run_turn(self, *, system: str, messages: list, tools: list) -> TurnGen:
        self.calls.append({"system": system, "messages": json.loads(json.dumps(messages)),
                           "tools": [t.get("name") for t in tools]})
        if not self.turns:
            raise RuntimeError("ScriptedLLM ran out of turns")
        turn = self.turns.pop(0)
        blocks, stop = (turn if isinstance(turn, tuple) else (turn, None))
        for b in blocks:
            if b["type"] == "text":
                yield {"type": "text", "text": b["text"]}
            elif b["type"] in ("tool_use", "server_tool_use"):
                yield {"type": "tool_start", "name": b["name"]}
        if stop is None:
            stop = "tool_use" if any(b["type"] == "tool_use" for b in blocks) else "end_turn"
        return TurnResult(blocks, stop)


class DemoLLM:
    """A deterministic stand-in writer used when no Anthropic key is configured.
    It follows the same protocol as the real model: search the knowledge base,
    save a draft, then summarise, so every part of the app can be exercised."""

    def __init__(self, settings: Settings):
        self.s = settings
        self._n = 0

    def _id(self) -> str:
        self._n += 1
        return f"toolu_demo_{self._n:04d}"

    @staticmethod
    def _last_user_text(messages: list) -> str:
        for m in reversed(messages):
            if m["role"] == "user":
                c = m["content"]
                if isinstance(c, str):
                    return c
                texts = [b.get("text", "") for b in c if b.get("type") == "text"]
                if texts:
                    return " ".join(texts)
        return ""

    def run_turn(self, *, system: str, messages: list, tools: list) -> TurnGen:
        last = messages[-1]
        results = [b for b in last["content"] if isinstance(last["content"], list)
                   and b.get("type") == "tool_result"] if last["role"] == "user" else []
        names = {t.get("name") for t in tools}
        ask = self._last_user_text(messages)
        topic = _brief_field(system, "Topic") or ask or "Our latest update"

        if not results:  # step 1: research
            block = {"type": "tool_use", "id": self._id(), "name": "search_knowledge_base",
                     "input": {"query": topic[:200], "limit": 4}}
            intro = ("Demo mode (no ANTHROPIC_API_KEY): I'll search the knowledge base and "
                     "assemble a draft from a template.\n\n")
            yield {"type": "text", "text": intro}
            yield {"type": "tool_start", "name": block["name"]}
            return TurnResult([{"type": "text", "text": intro}, block], "tool_use")

        prev_tool = _last_tool_name(messages)
        if prev_tool == "search_knowledge_base":  # step 2: write
            hits = _parse_json(results[0].get("content")) or []
            hits = [h for h in hits if isinstance(h, dict) and "title" in h]
            body = _demo_post(topic, hits, _brief_field(system, "Call to action")
                              or _brief_field(system, "Default call to action"))
            author = (re.search(r'set the draft\'s author to "([^"]+)"', system) or [None, ""])[1]
            title = topic.strip().rstrip(".")
            title = title[0].upper() + title[1:] if title else "Untitled"
            block = {"type": "tool_use", "id": self._id(), "name": "save_draft", "input": {
                "title": title[:120],
                "excerpt": f"A practical look at {title.lower()}.",
                "meta_description": f"{title}: what it is, why it matters and how to get started."[:158],
                "tags": [w for w in re.findall(r"[a-z]{4,}", title.lower())][:4],
                "author": author,
                "body_markdown": body,
                "sources": [h["title"] for h in hits],
            }}
            draft_id = _draft_id_from_history(messages)
            if draft_id:
                block["input"]["draft_id"] = draft_id
            yield {"type": "tool_start", "name": "save_draft"}
            return TurnResult([block], "tool_use")

        if prev_tool == "save_draft" and "publish_draft" in names and _wants_publish(ask):
            did = (_parse_json(results[0].get("content")) or {}).get("draft_id")
            block = {"type": "tool_use", "id": self._id(), "name": "publish_draft",
                     "input": {"draft_id": did}}
            yield {"type": "tool_start", "name": "publish_draft"}
            return TurnResult([block], "tool_use")

        text = ("I've saved a draft built from the knowledge base. In demo mode the writing "
                "is templated: add an ANTHROPIC_API_KEY to the site's environment for real "
                "drafting, research and revisions.")
        yield {"type": "text", "text": text}
        return TurnResult([{"type": "text", "text": text}], "end_turn")


def _brief_field(system: str, label: str) -> str:
    m = re.search(rf"^{re.escape(label)}: (.+)$", system, re.M)
    return m.group(1).strip() if m else ""


def _parse_json(content: Any) -> Any:
    if isinstance(content, list):
        content = "".join(c.get("text", "") for c in content if isinstance(c, dict))
    try:
        return json.loads(content) if isinstance(content, str) else content
    except ValueError:
        return None


def _last_tool_name(messages: list) -> str | None:
    for m in reversed(messages):
        if m["role"] == "assistant" and isinstance(m["content"], list):
            for b in reversed(m["content"]):
                if b.get("type") == "tool_use":
                    return b["name"]
    return None


def _draft_id_from_history(messages: list) -> str | None:
    for m in reversed(messages):
        if m["role"] == "user" and isinstance(m["content"], list):
            for b in m["content"]:
                if b.get("type") == "tool_result":
                    d = _parse_json(b.get("content"))
                    if isinstance(d, dict) and d.get("draft_id"):
                        return d["draft_id"]
    return None


def _wants_publish(text: str) -> bool:
    return bool(re.search(r"\bpublish\b", text, re.I))


def _demo_post(topic: str, hits: list[dict], cta: str) -> str:
    out = [f"*{topic.strip()}* is something our readers ask about often. "
           "Here's what you need to know."]
    if hits:
        out.append("## What we know")
        for h in hits[:3]:
            snippet = re.sub(r"\s+", " ", h.get("snippet", "")).strip()
            out.append(f"### {h['title']}\n\n{snippet[:500]}")
    else:
        out.append("## Background\n\n[TODO: the knowledge base has nothing on this topic yet. "
                   "Add documents so the writer has facts to work from.]")
    out.append("## Why it matters\n\n[TODO: the editor adds the brand's point of view here.]")
    out.append(f"## Next steps\n\n{cta or 'Get in touch to learn more.'}")
    return "\n\n".join(out)
