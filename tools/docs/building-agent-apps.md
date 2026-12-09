# Building agent apps for Adhara Engine

An **agent app** is a small, single-purpose AI product that runs as one container on
Adhara Engine: a blog writer, a support-reply drafter, a proposal generator, a data
analyst. Each one is useful on its own, can be deployed many times (one per client or
team), and can be sold as a product.

This guide is the pattern. [`blog-agent/`](../blog-agent/README.md) is the worked example. Copy it
and change the parts listed in [Make a new one](#make-a-new-one).

## 1. The shape: one container, three doors

```
             ┌──────────── your-agent container ────────────┐
  people ───▶│ /          chat UI                           │
  software ─▶│ /api/...   REST (+ SSE streaming)            │──▶ Claude API
  AI agents ▶│ /mcp       MCP server                        │──▶ your integrations
  engine ───▶│ /health                                      │
             │   one agent core: prompt + tools + loop      │
             │   one store: SQLite on a mounted volume      │
             └──────────────────────────────────────────────┘
```

All three doors call the **same service functions**. Never put logic in a route handler
or an MCP tool that the other doors can't reach. Why each door matters:

- **Chat UI**: how a customer tries it and gets value on day one. There's no build step: one HTML, one JS and one CSS file, served by the app.
- **REST API**: how it plugs into the rest of a business (Zapier, n8n, cron, a CMS). Include one *one-shot* endpoint (`POST /api/generate`) that does the whole job without a conversation.
- **MCP**: how other agents (Claude Code, Claude Desktop, a company's own agents) use it as a tool. This makes the app composable, and agents are a growing share of who calls software.

## 2. The engine contract

Apps get every platform feature for free by following five rules:

| Rule | Why |
|---|---|
| Listen on `0.0.0.0:$PORT` (default 8080) | The engine assigns ports and routes hostnames to them |
| Answer `GET /health` quickly with 200, without auth | Health-gated deploys: a bad release is rolled back automatically |
| Keep state only under one directory (`DATA_DIR=/data`) and mount a volume there | Containers are replaced on every deploy, rollback and restart |
| All configuration from env vars; secrets never in the image | `adhara-engine env set` per site; one image serves every customer |
| Run as a non-root user with a `HEALTHCHECK` | Safer defaults that marketplace reviews expect |

What the engine gives the container:

| Variable | Meaning |
|---|---|
| `PORT` | Port to listen on |
| `ADHARA_PUBLIC_URL` | The app's own URL (for links it generates) |
| `ADHARA_API_URL` | Adhara Web API base, when the workspace is linked to Adhara Web |
| `STORAGE_<NAME>_PATH` | Path of each mounted storage connection |

Credentials (Anthropic key, Adhara Web key, webhook secrets) are **site env vars** the
operator sets. The engine deliberately doesn't inject workspace keys into containers.

Deploy and wire up storage:

```bash
adhara-engine app up T/W my-agent ./my-agent --health /health
adhara-engine storage add T/W my-agent-data --kind volume
adhara-engine site mount T/W/my-agent my-agent-data --at /data --restart
adhara-engine env set T/W/my-agent ANTHROPIC_API_KEY=…
adhara-engine env set T/W/my-agent AGENT_API_KEY=…
```

Releases, rollback, retention, logs and custom domains then work like any other site.

## 3. The agent core

Keep it small and explicit:

1. **Context objects** the customer manages in the UI: for the blog agent, brand voices, writers and knowledge base documents. These turn a generic model into *their* writer. They're the product's real value and its lock-in.
2. **A system prompt built from those objects** once per session and stored with it. A stable prefix is cacheable (`cache_control`), which makes long sessions cheap.
3. **A few tools** with tight, well-described schemas. The model should *save* its output through a tool (`save_draft`), not paste it in chat. This gives you structured fields (title, excerpt, tags…), revisions and an audit trail.
4. **A manual tool loop** over a streaming request:
   - Stream (`messages.stream`), and forward text and tool activity to the UI as small events.
   - Set `eager_input_streaming` on your tools, and **validate every tool input** before running it. Return an error `tool_result` for invalid input; the model fixes it on the next turn.
   - Handle stop reasons: `tool_use` → run the tools; `pause_turn` → re-send to continue; `max_tokens` → if it cut off a tool call, return an error result asking for a shorter one; `refusal` → stop and say so.
   - Cap steps per message (`AGENT_MAX_TURNS`).
   - Persist the message history after each step. On a failure, drop a trailing assistant turn whose tool calls never got results, so the next message works.
5. **Side effects behind gates.** Anything irreversible or public (publishing, sending email, charging money) is a tool the model only gets when the session allows it. The prompt tells the model to wait for approval, and a human-facing button does the same thing without the model.
6. **A pluggable backend**: the real model, a *demo* backend (works with no API key, so anyone can deploy and click around), and a *scripted* backend for tests. Tests never call the API.

Model defaults: `claude-opus-5-5`, effort from an env var (`AGENT_EFFORT`), streaming, a
32k output cap. Server tools such as web search (`web_search_20260318`) are a single
dict in the tool list, and their results come back in the same response.

## 4. Integrations as adapters

Each outside system is one small class behind an env var, with one payload shape:

- **Knowledge in**: a built-in store (SQLite + BM25 is enough to start) plus an HTTP adapter with a two-endpoint contract (`/search`, `/documents/{id}`) any existing system can implement.
- **Results out**: `file` (works with no setup), `webhook` (HMAC-signed, so it works with anything) and first-party destinations such as `adhara_web`. When a destination's API is unconfirmed, write the adapter against an *assumed contract*, mark it clearly, and test it, so the swap is a one-file change.

## 5. Security checklist

- [ ] `AGENT_API_KEY` bearer auth on `/api` and `/mcp`, compared in constant time. `/health` stays open.
- [ ] No secrets in the image, the repo or logs; `.env` is git-ignored, and `.env.example` documents the variables.
- [ ] Tool inputs validated, and tool outputs size-capped (read at most N characters of a document).
- [ ] Irreversible actions gated (see 3.5).
- [ ] Untrusted content (web pages, KB documents) is data, not instructions. Say so in the prompt and never let it widen what tools can do.
- [ ] MCP server built with `host="0.0.0.0"` behind the engine's proxy, and with auth when exposed.

## 6. Packaging it as a product

The same container is the product. You sell configurations and service around it:

| Offer | How |
|---|---|
| **Per-customer instance** | One site per customer workspace, with its own volume, keys and domain (`blog.customer.com`). Engine tenants give you isolation and per-tenant billing. |
| **Marketplace listing** | Publish the image to a registry; customers deploy it on their own Adhara Engine (see `marketplace/`) with `adhara-engine app up … -i registry/blog-agent:1.2.0`. |
| **Bring-your-own-key vs. included usage** | BYO `ANTHROPIC_API_KEY` for self-serve; included usage for managed plans (report `usage` events to meter). |
| **Tiers by context** | Number of brand voices, writers, KB size, auto-publish and integrations. |

Versioning: tag images (`blog-agent:1.2.0`), keep the SQLite schema additive (`CREATE … IF NOT EXISTS`, new nullable columns), and rely on engine release snapshots for one-click rollback.

## Make a new one

1. Copy `tools/blog-agent` to `tools/<your-agent>`.
2. Replace the **context objects** (`store.py` tables, UI library pages) with your domain's: for a support agent, a tone guide, policies and macros.
3. Rewrite `prompts.py` for the job, and change the tools in `agent.py`: keep `search_knowledge_base`, and replace `save_draft`/`publish_draft` with your output and action.
4. Replace or add adapters in `publishers.py` for where results go.
5. Update `mcp_tools.py` so agents get the one-shot tool, plus read, revise and act.
6. Update `DemoLLM` so the demo produces something plausible for your domain.
7. Run `pytest -q`, then deploy with the commands in section 2 and click through in demo mode before adding a key.

The [`adhara-agent-app` skill](../skills/adhara-agent-app/SKILL.md) walks Claude Code through exactly these steps.
