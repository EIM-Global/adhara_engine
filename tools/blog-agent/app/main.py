"""Blog Agent: REST API + chat UI + MCP server in one container.

  GET  /                       chat UI
  GET  /health                 health check (used by Adhara Engine)
       /api/...                REST API (see README)
       /mcp                    MCP server (streamable HTTP)
  GET  /published/{slug}       posts published with the built-in file publisher

Run: uvicorn --factory app.main:create_app
"""
from __future__ import annotations

import contextlib
import hmac
import json
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .agent import Agent, AgentError, Busy
from .config import Settings, settings as default_settings
from .kb import KnowledgeBase
from .mcp_tools import build_mcp
from .publishers import PublishError, get_publisher, render_html
from .store import Store, slugify

STATIC = Path(__file__).parent / "static"
VERSION = "0.1.0"


# ── request models ─────────────────────────────────────────────────────
class Profile(BaseModel):
    model_config = {"extra": "allow"}
    name: str


class Brief(BaseModel):
    topic: str = ""
    angle: str = ""
    audience: str = ""
    keywords: str = ""
    length: str = ""
    cta: str = ""
    notes: str = ""


class SessionIn(BaseModel):
    title: str = ""
    brand_voice: str | None = None
    writer: str | None = None
    brief: Brief = Field(default_factory=Brief)
    web_research: bool | None = None
    auto_publish: bool | None = None


class MessageIn(BaseModel):
    text: str = Field(min_length=1, max_length=20000)


class KbDocIn(BaseModel):
    title: str = Field(min_length=1)
    text: str = Field(min_length=1, max_length=2_000_000)
    source: str | None = None


class DraftPatch(BaseModel):
    title: str | None = None
    slug: str | None = None
    excerpt: str | None = None
    meta_description: str | None = None
    tags: list[str] | None = None
    author: str | None = None
    body_markdown: str | None = None


class GenerateIn(BaseModel):
    brief: Brief
    brand_voice: str | None = None
    writer: str | None = None
    instructions: str = ""
    web_research: bool | None = None
    publish: bool = False


# ── app factory ────────────────────────────────────────────────────────
def create_app(settings: Settings | None = None, llm: Any = None) -> FastAPI:
    s = settings or default_settings
    store = Store(s.db_path)
    kb = KnowledgeBase(store, s)
    if llm is None:
        if s.demo_mode:
            from .llm import DemoLLM
            llm = DemoLLM(s)
        else:
            from .llm import ClaudeLLM
            llm = ClaudeLLM(s)
    agent = Agent(s, store, kb, llm)
    mcp = build_mcp(agent)
    mcp_app = mcp.streamable_http_app(streamable_http_path="/mcp", host="0.0.0.0")

    @contextlib.asynccontextmanager
    async def lifespan(_app: FastAPI):
        async with mcp.session_manager.run():
            yield

    app = FastAPI(title="Blog Agent", version=VERSION, lifespan=lifespan)
    app.state.agent, app.state.store, app.state.settings = agent, store, s
    app.router.routes.extend(mcp_app.routes)  # /mcp, without a sub-app redirect

    @app.middleware("http")
    async def require_key(request: Request, call_next):
        p = request.url.path
        if s.api_key and (p.startswith("/api/") or p.startswith("/mcp")):
            auth = request.headers.get("authorization", "")
            token = auth[7:] if auth.lower().startswith("bearer ") else request.headers.get("x-api-key", "")
            if not hmac.compare_digest(token.encode(), s.api_key.encode()):
                return JSONResponse({"detail": "missing or invalid API key"}, status_code=401)
        return await call_next(request)

    def not_found(what: str):
        raise HTTPException(404, f"{what} not found")

    # ── meta ──
    @app.get("/health")
    def health():
        return {"status": "ok", "version": VERSION}

    @app.get("/api/info")
    def info():
        try:
            pub = get_publisher(s).describe()
        except PublishError as e:
            pub = {"publisher": s.publisher, "error": str(e)}
        return {"version": VERSION, "demo_mode": s.demo_mode, "model": None if s.demo_mode else s.model,
                "web_research": s.web_research and not s.demo_mode, "auto_publish_default": s.auto_publish_default,
                "knowledge_base": {"builtin": True, "external": bool(s.kb_http_url)},
                "publishing": pub, "auth": bool(s.api_key)}

    # ── brand voices / writers ──
    for kind, getter, lister, upsert, delete in (
            ("brand-voices", store.get_brand_voice, store.list_brand_voices, store.upsert_brand_voice,
             store.delete_brand_voice),
            ("writers", store.get_writer, store.list_writers, store.upsert_writer, store.delete_writer)):
        def register(kind=kind, getter=getter, lister=lister, upsert=upsert, delete=delete):
            @app.get(f"/api/{kind}", name=f"list_{kind}")
            def _list():
                return lister()

            @app.post(f"/api/{kind}", name=f"create_{kind}")
            def _create(body: Profile):
                return upsert(body.model_dump())

            @app.get(f"/api/{kind}/{{pid}}", name=f"get_{kind}")
            def _get(pid: str):
                return getter(pid) or not_found(kind)

            @app.put(f"/api/{kind}/{{pid}}", name=f"update_{kind}")
            def _update(pid: str, body: Profile):
                if not getter(pid):
                    not_found(kind)
                return upsert({**body.model_dump(), "id": pid})

            @app.delete(f"/api/{kind}/{{pid}}", name=f"delete_{kind}")
            def _delete(pid: str):
                return {"deleted": delete(pid)}
        register()

    # ── knowledge base ──
    @app.get("/api/kb/documents")
    def kb_list():
        return store.list_kb_docs()

    @app.post("/api/kb/documents")
    def kb_add(body: KbDocIn):
        return store.add_kb_doc(body.title, body.text, body.source)

    @app.get("/api/kb/documents/{did}")
    def kb_get(did: str):
        return store.get_kb_doc(did) or not_found("document")

    @app.delete("/api/kb/documents/{did}")
    def kb_delete(did: str):
        return {"deleted": store.delete_kb_doc(did)}

    @app.get("/api/kb/search")
    def kb_search(q: str, limit: int = 5):
        return kb.search(q, max(1, min(limit, 20)))

    # ── sessions (chat) ──
    @app.get("/api/sessions")
    def sessions():
        return store.list_sessions()

    @app.post("/api/sessions")
    def new_session(body: SessionIn):
        try:
            return agent.create_session(title=body.title, brand_voice=body.brand_voice, writer=body.writer,
                                        brief=body.brief.model_dump(),
                                        options={"web_research": body.web_research,
                                                 "auto_publish": body.auto_publish})
        except AgentError as e:
            raise HTTPException(400, str(e))

    @app.get("/api/sessions/{sid}")
    def get_session(sid: str):
        sess = store.get_session(sid) or not_found("session")
        sess.pop("messages", None)  # raw model history stays server-side
        sess["drafts"] = [{k: d[k] for k in ("id", "title", "status", "revision")}
                          for d in store.list_drafts(sid)]
        return sess

    @app.delete("/api/sessions/{sid}")
    def delete_session(sid: str):
        return {"deleted": store.delete_session(sid)}

    @app.post("/api/sessions/{sid}/messages")
    async def send_message(sid: str, body: MessageIn, request: Request):
        """Streams Server-Sent Events: text, tool, kb_results, research, draft,
        published, notice, error, usage, then done."""
        if not store.get_session(sid, full=False):
            not_found("session")
        gen = agent.chat(sid, body.text)
        try:
            first = await run_in_threadpool(next, gen)
        except Busy as e:
            raise HTTPException(409, str(e))
        except AgentError as e:
            raise HTTPException(400, str(e))

        def events():
            yield _sse(first)
            for ev in gen:
                yield _sse(ev)

        return StreamingResponse(events(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    # ── drafts ──
    @app.get("/api/drafts")
    def drafts(session_id: str | None = None):
        return store.list_drafts(session_id)

    @app.get("/api/drafts/{did}")
    def draft(did: str, html: bool = False):
        d = store.get_draft(did) or not_found("draft")
        if html:
            d["body_html"] = render_html(d.get("body_markdown") or "")
        return d

    @app.patch("/api/drafts/{did}")
    def edit_draft(did: str, body: DraftPatch):
        d = store.get_draft(did) or not_found("draft")
        fields = {**d, **body.model_dump(exclude_none=True)}
        if body.slug is not None:
            fields["slug"] = slugify(body.slug)
        return store.save_draft(d["session_id"], fields, did)

    @app.delete("/api/drafts/{did}")
    def delete_draft(did: str):
        return {"deleted": store.delete_draft(did)}

    @app.post("/api/drafts/{did}/publish")
    async def publish(did: str):
        try:
            return await run_in_threadpool(agent.publish, did)
        except AgentError as e:
            raise HTTPException(404, str(e))
        except PublishError as e:
            raise HTTPException(502, str(e))

    # ── one-shot generation (automations) ──
    @app.post("/api/generate")
    async def generate(body: GenerateIn):
        try:
            return await run_in_threadpool(
                lambda: agent.generate(brief=body.brief.model_dump(), brand_voice=body.brand_voice,
                                       writer=body.writer, instructions=body.instructions,
                                       publish=body.publish, web_research=body.web_research))
        except AgentError as e:
            raise HTTPException(400, str(e))

    # ── built-in "website" for the file publisher ──
    @app.get("/published/{slug}", response_class=HTMLResponse)
    def published(slug: str):
        path = s.data_dir / "published" / f"{slugify(slug)}.md"
        if not path.is_file():
            not_found("post")
        text = path.read_text()
        meta, body = {}, text
        if text.startswith("---\n"):
            head, _, body = text[4:].partition("\n---\n")
            for line in head.splitlines():
                k, _, v = line.partition(": ")
                with contextlib.suppress(ValueError):
                    meta[k] = json.loads(v)
        return _post_page(meta, render_html(body))

    # ── UI ──
    @app.get("/", include_in_schema=False)
    def index():
        return FileResponse(STATIC / "index.html")

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app


def _sse(ev: dict) -> str:
    return f"event: {ev['type']}\ndata: {json.dumps(ev, default=str)}\n\n"


def _post_page(meta: dict, body_html: str) -> str:
    from html import escape
    title = escape(str(meta.get("title", "Post")))
    byline = " · ".join(escape(str(x)) for x in (meta.get("author"), meta.get("date")) if x)
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{title}</title>
<meta name="description" content="{escape(str(meta.get('meta_description', '')))}">
<link rel="stylesheet" href="/static/app.css"></head>
<body class="post-page"><article class="post"><p class="eyebrow">Published by Blog Agent</p>
<h1>{title}</h1><p class="byline">{byline}</p><div class="prose">{body_html}</div></article></body></html>"""

