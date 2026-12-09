# Blog Agent

A blog-writing agent packaged as one container: a **chat UI**, a **REST API** and an
**MCP server**. You give it a brand voice, a writer persona and a knowledge base;
it researches (knowledge base and, optionally, the web), drafts and revises posts
with you, and publishes them to Adhara Web, a webhook or its own built-in pages.

It's the reference app for [building agent apps on Adhara Engine](../docs/building-agent-apps.md).

```
            ┌──────────────── blog-agent container ───────────────┐
 browser ──▶│ /            chat UI (static, no build step)        │
 scripts ──▶│ /api/...     REST + SSE streaming                   │──▶ Claude API (writer)
 Claude  ──▶│ /mcp         MCP server (streamable HTTP)           │──▶ web search (server tool)
 engine  ──▶│ /health                                             │──▶ external KB (optional)
            │  agent loop ─ tools: search_knowledge_base,         │──▶ Adhara Web / webhook / file
            │               read_knowledge_document, save_draft,  │
            │               publish_draft (opt-in), web_search    │
            │  SQLite in /data: voices, writers, sessions,        │
            │               drafts, knowledge base                │
            └─────────────────────────────────────────────────────┘
```

## Run it

**On Adhara Engine** (the point of this app):

```bash
adhara-engine app up acme/marketing blog-agent tools/blog-agent --health /health
adhara-engine storage add acme/marketing blog-data --kind volume
adhara-engine site mount acme/marketing/blog-agent blog-data --at /data --restart
adhara-engine env set acme/marketing/blog-agent ANTHROPIC_API_KEY=sk-ant-...
adhara-engine env set acme/marketing/blog-agent AGENT_API_KEY=$(openssl rand -hex 24)
```

Then open the site URL. Without `ANTHROPIC_API_KEY` it runs in **demo mode**:
the same flow with a templated writer, so you can try everything before adding a key.

**Locally:**

```bash
cd tools/blog-agent
python -m venv .venv && . .venv/bin/activate && pip install -r requirements-dev.txt
DATA_DIR=./data uvicorn --factory app.main:create_app --reload --port 8080
pytest -q   # tests use a scripted model, no API key needed
```

**With Docker:** `docker build -t blog-agent . && docker run -p 8080:8080 -v blog-data:/data -e ANTHROPIC_API_KEY blog-agent`

## How you use it

1. **Brand voices**: who the brand is, audience, tone, do/don't, vocabulary, words to avoid, default call to action, example passages.
2. **Writers**: the people posts are written as (name, role, bio, expertise, style, byline).
3. **Knowledge base**: paste or upload product docs, positioning, past posts. The writer must use it as its source of truth and marks gaps as `[TODO: …]` instead of inventing facts.
4. **New post**: pick voice and writer, fill in the brief (topic, angle, audience, length, keywords, CTA, notes) and choose whether web research is on and whether the agent may publish.
5. **Chat**: the agent searches, writes, saves a draft (shown on the right) and summarises. Ask for changes and it revises the same draft (revision numbers go up).
6. **Publish**: with the button, the API, or by the agent itself if the session allows it (it only publishes after you approve).

## Configuration

All configuration is environment variables. See [`.env.example`](.env.example).

| Variable | Default | |
|---|---|---|
| `ANTHROPIC_API_KEY` | — | Enables the real writer. Without it: demo mode. |
| `ANTHROPIC_MODEL` | `claude-opus-5-5` | Model for the writer. |
| `AGENT_EFFORT` | `high` | `low` / `medium` / `high` / `xhigh` / `max`: depth vs. speed and cost. |
| `AGENT_MAX_TOKENS`, `AGENT_MAX_TURNS` | `32000`, `14` | Output cap per model turn; tool-loop steps per message. |
| `AGENT_API_KEY` | — | Requires `Authorization: Bearer …` on `/api` and `/mcp`. The UI asks for it once. |
| `DATA_DIR` | `/data` | SQLite database and file-published posts. **Mount a volume here.** |
| `WEB_RESEARCH` | `true` | Offer the web search tool (per-session toggle in the UI). |
| `WEB_RESEARCH_DOMAINS` | — | Comma-separated allow-list for web research. |
| `KB_HTTP_URL`, `KB_HTTP_TOKEN` | — | External knowledge base (contract below), searched alongside the built-in one. |
| `PUBLISHER` | `adhara_web` if `ADHARA_API_URL` is set, else `file` | `file`, `webhook` or `adhara_web`. |
| `AUTO_PUBLISH` | `false` | Default for the per-session "agent may publish" switch. |
| `ADHARA_API_URL` | injected by the engine | Adhara Web API base (when the workspace is linked to Adhara Web). |
| `ADHARA_API_KEY`, `ADHARA_WORKSPACE_ID` | — | Adhara Web credentials. Set them as site env vars; the engine doesn't inject keys. |
| `ADHARA_POSTS_PATH` | `/api/v1/blog/posts` | Posts endpoint path on Adhara Web. |
| `PUBLISH_WEBHOOK_URL`, `PUBLISH_WEBHOOK_TOKEN`, `PUBLISH_WEBHOOK_SECRET` | — | Webhook publisher; the secret adds an HMAC signature. |

## Publishing destinations

Every publisher sends the same JSON:

```json
{ "title": "…", "slug": "…", "excerpt": "…", "meta_description": "…", "tags": ["…"],
  "author": "…", "content_markdown": "…", "content_html": "…", "sources": ["…"],
  "status": "published", "source": "adhara-blog-agent", "draft_id": "dft_…", "revision": 2 }
```

- **file** (default): writes `DATA_DIR/published/<slug>.md` with front matter and serves it at `/published/<slug>`. This needs no setup and is useful for demos and static-site pipelines.
- **webhook**: `POST PUBLISH_WEBHOOK_URL`. With a secret it adds `X-Adhara-Timestamp` and `X-Adhara-Signature: sha256=HMAC(secret, "<timestamp>.<body>")`. Responding with `{"id", "url"}` records the live URL.
- **adhara_web**: creates the post on Adhara Web (adharaweb.com) and updates it on republish.
  > **Assumed contract.** Adhara Web's blog API isn't published yet. The adapter assumes
  > `POST {ADHARA_API_URL}{ADHARA_POSTS_PATH}` → `{id, url}` to create, and `PUT …/{id}` to update,
  > with `Authorization: Bearer ADHARA_API_KEY` and `X-Workspace-Id`. When the real API exists, adjust
  > `AdharaWebPublisher` in [`app/publishers.py`](app/publishers.py): the class is about 40 lines and has its own test.

## External knowledge base contract

To connect an existing KB (a docs site, a vector store, Notion export service…), expose:

```
GET {KB_HTTP_URL}/search?q=<query>&limit=<n>   → {"results": [{"id", "title", "snippet", "url", "score"?}]}
GET {KB_HTTP_URL}/documents/{id}               → {"id", "title", "text", "url"}
```

with optional `Authorization: Bearer KB_HTTP_TOKEN`. Results are merged with the built-in KB, and an
outage is reported to the model rather than failing the request.

## REST API

Interactive docs at `/docs`. The main endpoints:

| | |
|---|---|
| `GET /health` | Health (unauthenticated) |
| `GET /api/info` | Mode, model, publisher, features |
| `GET/POST /api/brand-voices`, `GET/PUT/DELETE /api/brand-voices/{id}` | Brand voices (upsert by name on POST) |
| `GET/POST /api/writers`, `GET/PUT/DELETE /api/writers/{id}` | Writers |
| `GET/POST /api/kb/documents`, `GET/DELETE /api/kb/documents/{id}`, `GET /api/kb/search?q=` | Knowledge base |
| `POST /api/sessions` | Start a session: `{brand_voice, writer, brief: {topic, angle, audience, keywords, length, cta, notes}, web_research, auto_publish}` |
| `POST /api/sessions/{id}/messages` | Send a message; **streams SSE** events: `text`, `tool_start`, `tool`, `kb_results`, `research`, `research_results`, `draft`, `published`, `notice`, `error`, `usage`, `done` |
| `GET /api/sessions/{id}` | Transcript and drafts |
| `GET /api/drafts[?session_id=]`, `GET /api/drafts/{id}?html=true`, `PATCH /api/drafts/{id}` | Drafts |
| `POST /api/drafts/{id}/publish` | Publish (502 with the reason if the destination fails) |
| `POST /api/generate` | One shot for automations: `{brief, brand_voice, writer, instructions, publish}` → `{draft, message, errors}` |

```bash
curl -s $URL/api/generate -H "Authorization: Bearer $KEY" -H 'content-type: application/json' \
  -d '{"brand_voice":"Adhara","writer":"Sam Rivera","brief":{"topic":"Why rollbacks should be boring"}}'
```

## MCP server

`/mcp` (streamable HTTP) exposes these tools: `list_brand_voices`, `list_writers`, `upsert_brand_voice`,
`upsert_writer`, `search_knowledge_base`, `add_knowledge_document`, `write_blog_post`,
`get_draft`, `list_drafts`, `revise_draft` and `publish_draft`.

```bash
claude mcp add --transport http blog-agent https://blog-agent.example.com/mcp \
  --header "Authorization: Bearer $AGENT_API_KEY"
```

Then in Claude Code: *"Use blog-agent to write a post about our new rollback feature in the Adhara voice as Sam, then show me the draft."*

## Code map

| File | |
|---|---|
| `app/main.py` | FastAPI app factory: REST, SSE, auth, static UI, published pages; mounts MCP |
| `app/agent.py` | The tool-use loop, tool schemas and validation, stop-reason handling, publish, one-shot generate and revise |
| `app/llm.py` | Model backends: `ClaudeLLM` (streaming Messages API), `DemoLLM` (no key), `ScriptedLLM` (tests) |
| `app/prompts.py` | System prompt from brand voice, writer and brief (stored per session, so it's cacheable) |
| `app/kb.py` | Built-in BM25 knowledge base plus the external KB client |
| `app/publishers.py` | `file`, `webhook`, `adhara_web` publishers |
| `app/mcp_tools.py` | MCP tools over the same services |
| `app/store.py` | SQLite persistence |
| `app/static/` | Chat UI (vanilla JS/CSS, Celestial Gold tokens) |

## Model notes

- The writer streams (`messages.stream`). Tool inputs stream eagerly, and each tool input is validated before it runs. An invalid or truncated call goes back to the model as an error result rather than being executed.
- `pause_turn` (a long web search) is resumed automatically. `refusal` and `max_tokens` are reported in the chat.
- Thinking is on by default for this model. Depth is tuned with `AGENT_EFFORT`, not a token budget.
- The system prompt is fixed per session and cached (`cache_control`), so long revision conversations stay cheap.
