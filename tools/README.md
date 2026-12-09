# tools/ — agent apps for Adhara Engine (incubator)

Small, self-contained applications that run *on* Adhara Engine, plus the guide
and Claude skill for building more of them. This folder is an incubator: each
app is independent of the engine's code and can move to its own repository
without changes.

| Path | What it is |
|------|------------|
| [`docs/building-agent-apps.md`](docs/building-agent-apps.md) | The guide: the app contract, the API + chat UI + MCP pattern, config and secrets, storage, deploy, packaging as a product |
| [`skills/adhara-agent-app/`](skills/adhara-agent-app/SKILL.md) | A Claude Code skill that builds a new agent app from the template and deploys it |
| [`blog-agent/`](blog-agent/README.md) | Reference app: a blog-writing agent with brand voices, writer personas, a knowledge base, web research and publishing to Adhara Web |

Install the skill for Claude Code:

```bash
mkdir -p ~/.claude/skills && cp -r tools/skills/adhara-agent-app ~/.claude/skills/
```
