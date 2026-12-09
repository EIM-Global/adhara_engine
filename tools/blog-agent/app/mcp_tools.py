"""MCP server (streamable HTTP at /mcp): lets Claude Code, Claude Desktop or another
agent use the blog writer as a tool. Same services as the REST API."""
from __future__ import annotations

from typing import Any

import anyio
from mcp.server.mcpserver import MCPServer

from .agent import Agent, AgentError
from .publishers import PublishError


def _short(d: dict | None) -> dict | None:
    if not d:
        return d
    return {k: d.get(k) for k in ("id", "title", "slug", "status", "revision", "excerpt",
                                  "meta_description", "tags", "author", "published_url", "updated_at")}


def build_mcp(agent: Agent) -> MCPServer:
    mcp = MCPServer(
        name="blog-agent",
        title="Blog Agent",
        instructions=(
            "A blog writer with brand voices, writer personas and a knowledge base. "
            "Typical flow: list_brand_voices and list_writers, optionally "
            "add_knowledge_document, then write_blog_post with a brief; review with "
            "get_draft, refine with revise_draft, and publish_draft when the user approves. "
            "Writing a post takes a minute or two."),
    )
    store, kb = agent.store, agent.kb

    async def off(fn, *a, **kw):
        return await anyio.to_thread.run_sync(lambda: fn(*a, **kw))

    @mcp.tool()
    async def list_brand_voices() -> list[dict]:
        """List the brand voices the writer can use."""
        return store.list_brand_voices()

    @mcp.tool()
    async def list_writers() -> list[dict]:
        """List the writer personas (bylines) the writer can write as."""
        return store.list_writers()

    @mcp.tool()
    async def upsert_brand_voice(name: str, summary: str = "", audience: str = "", tone: str = "",
                                 do: list[str] | None = None, dont: list[str] | None = None,
                                 vocabulary: list[str] | None = None, cta: str = "",
                                 examples: str = "") -> dict:
        """Create or update a brand voice (matched by name)."""
        return store.upsert_brand_voice(dict(name=name, summary=summary, audience=audience, tone=tone,
                                             do=do, dont=dont, vocabulary=vocabulary, cta=cta,
                                             examples=examples))

    @mcp.tool()
    async def upsert_writer(name: str, title: str = "", bio: str = "", expertise: str = "",
                            style: str = "", byline: str = "") -> dict:
        """Create or update a writer persona (matched by name)."""
        return store.upsert_writer(dict(name=name, title=title, bio=bio, expertise=expertise,
                                        style=style, byline=byline))

    @mcp.tool()
    async def search_knowledge_base(query: str, limit: int = 5) -> list[dict]:
        """Search the knowledge base the writer draws facts from."""
        return await off(kb.search, query, max(1, min(limit, 10)))

    @mcp.tool()
    async def add_knowledge_document(title: str, text: str, source: str = "") -> dict:
        """Add a document (product notes, positioning, a past post…) to the knowledge base."""
        return store.add_kb_doc(title, text, source or None)

    @mcp.tool()
    async def write_blog_post(topic: str, brand_voice: str = "", writer: str = "", angle: str = "",
                              audience: str = "", keywords: str = "", length: str = "",
                              cta: str = "", notes: str = "", web_research: bool = True,
                              publish: bool = False) -> dict[str, Any]:
        """Research and write a blog post from a brief; returns the saved draft.
        brand_voice and writer are names or ids. Set publish only if the user asked."""
        brief = dict(topic=topic, angle=angle, audience=audience, keywords=keywords,
                     length=length, cta=cta, notes=notes)
        try:
            r = await off(agent.generate, brief=brief, brand_voice=brand_voice or None,
                          writer=writer or None, publish=publish, web_research=web_research)
        except AgentError as e:
            return {"error": str(e)}
        return {**r, "draft": r["draft"]}

    @mcp.tool()
    async def get_draft(draft_id: str) -> dict:
        """Get a draft, including its full Markdown body."""
        d = store.get_draft(draft_id)
        return d or {"error": "draft not found"}

    @mcp.tool()
    async def list_drafts() -> list[dict]:
        """List drafts, newest first (without bodies)."""
        return [_short(d) for d in store.list_drafts()]

    @mcp.tool()
    async def revise_draft(draft_id: str, instructions: str) -> dict:
        """Ask the writer to revise a draft, continuing its writing session."""
        try:
            return await off(agent.revise, draft_id, instructions)
        except AgentError as e:
            return {"error": str(e)}

    @mcp.tool()
    async def publish_draft(draft_id: str) -> dict:
        """Publish a draft to the configured destination. Only when the user approved it."""
        try:
            return _short(await off(agent.publish, draft_id)) or {}
        except (AgentError, PublishError) as e:
            return {"error": str(e)}

    return mcp
