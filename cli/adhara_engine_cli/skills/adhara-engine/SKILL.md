---
name: adhara-engine
description: Operate an Adhara Engine instance — list tenants/workspaces/sites, deploy or rebuild, restart, stop, roll back, set env vars, create scoped tokens. Use whenever the user mentions Adhara Engine, a site path like tenant/workspace/site, or asks to deploy, redeploy, rebuild, roll back or manage apps "on the engine".
---

# Operating Adhara Engine

Adhara Engine hosts containerised apps called **sites**, grouped as
`tenant/workspace/site`, plus one-off program runs called **jobs**.

## How to talk to it

Prefer the `adhara-engine` MCP tools when they are available (tool names like
`engine_overview`, `deploy_app`, `get_site`). Otherwise use the CLI:

```bash
adhara-engine --json <command>   # machine-readable; progress goes to stderr
```

If neither works, check the connection with `adhara-engine whoami` (who the token
is, which workspaces it reaches, its default workspace). Not connected at all → use
the `adhara-setup` skill (`adhara-engine setup`). Connections are saved as profiles in
`~/.config/adhara-engine/config.json` (`adhara-engine profile list|use`, `-P NAME`
per command; env `ADHARA_ENGINE_URL` / `ADHARA_ENGINE_TOKEN` override). Raw REST is
documented in `AGENT_GUIDE.md` at the repository root.

References: sites are `tenant/workspace/site` or a UUID; workspaces are
`tenant/workspace` or a UUID. A profile made by `setup` has a **default workspace**:
MCP tools that take `workspace` use it when you leave it out.

## Start by looking

- MCP: `engine_overview` → every workspace and site the token can reach.
- CLI: `adhara-engine site list -w tenant/workspace`, `adhara-engine site info T/W/S`.

## Common operations

| Goal | MCP tool | CLI |
|---|---|---|
| Rebuild from configured source (git/upload/image) | `deploy_site` | `site deploy T/W/S` |
| Ship new code from files/directory | `deploy_app` / `push_source` | `app up T/W SLUG DIR` / `site push T/W/S DIR` |
| Run a registry image (another tool instance) | `deploy_app` with `image` | `app up T/W SLUG -i IMAGE -p PORT` |
| Private registry login | `list_registry_logins` / `set_registry_login` | `registry logins -w T/W` / `registry login HOST -u USER --password-stdin -w T/W` |
| Restart current image (no rebuild) | `restart_site` | `site restart T/W/S` |
| Release history | `list_releases` | `site releases T/W/S` |
| Old releases / disk use | `get_cleanup_policy`, `set_cleanup_policy`, `cleanup_releases` (dry run first) | `site retention T/W/S`, `site cleanup T/W/S --dry-run`, `retention policy` |
| Persistent files / buckets for a site | `list_storage` → `add_storage` (if needed) → `mount_storage` | `storage list T/W`, `storage add T/W NAME --kind …`, `site mount T/W/S NAME --at /path --restart` |
| What storage a site has | `list_mounts` | `site mounts T/W/S` |
| Keep a known-good version forever | `pin_release` | `site pin T/W/S N` |
| Undo a bad release | `rollback_site` (`preview_only=True` first) | `site rollback T/W/S [--version N] [--keep-env]` |
| Set env vars | `set_env` (restarts) | `env set T/W/S KEY VALUE` then `site restart` |
| Status, deployments, pipelines | `get_site` | `site info`, `deploy list`, `pipeline list` |
| Logs | `get_logs` | `site logs T/W/S -n 200` |
| Run a command in the container | `exec_in_site` | `site exec T/W/S -- cmd` |
| Run a program once | `run_program` | `run T/W -d DIR -r python -- python main.py` |
| Custom domain for a site | `add_domain` → user adds DNS → `verify_domain` | `domain add T/W/S DOMAIN`, `domain verify T/W/S DOMAIN` |
| Who am I / what can I reach | `engine_overview` | `whoami` |

CLI commands that start a pipeline wait for it and exit non-zero on failure; the
MCP tools return a stage-by-stage summary with the failing stage's log tail.

## Rules

- **Confirm before destructive or outward-facing actions** the user did not ask for:
  stopping or deleting sites, rolling back production, revealing secret values
  (`get_env` with `reveal`), creating tokens, cleaning up releases or tightening the
  cleanup policy (cleaned-up releases can't be rolled back to — show the dry run first).
- Storage: files written in a container outside a mounted folder are lost when it is
  replaced, so mount a volume for app data. Only store bucket keys the user gave you for
  that purpose and never repeat them. `remove_storage` with `delete_data` and unmounting
  storage from a production site need the user's go-ahead.
  The `agent` token preset can mount existing storage but not create connections
  (that needs `workspace:update`).
- Registry credentials: only store ones the user gave you for that purpose (ideally a
  read-only pull token), never repeat them back, and prefer that the user runs
  `adhara-engine registry login` themselves. The `agent` token preset can use stored
  logins but not create them (that needs `workspace:update`).
- Never put secrets in uploaded files; use `set_env`. Directory uploads already skip
  `.env*`, keys and `.git`.
- `exec_in_site` changes are lost on the next deploy — fix the source for anything permanent.
- After any deploy, report the result: pipeline status, the `url` the engine returns
  (`SITE.WORKSPACE.TENANT.<platform domain>` — `.localhost` on a laptop) and host port.
- Custom domains: `add_domain` returns the DNS records to create — give them to the user
  verbatim; you can't create DNS records yourself. Once they say it's done, call
  `verify_domain`. Routing is applied as soon as the domain is added; HTTPS certificates
  come from Let's Encrypt once DNS points at the engine.
- For an AI agent's own access, create a scoped token rather than using an admin token:
  `adhara-engine token create NAME --workspace T/W --preset agent` (presets: viewer,
  deployer, runner, agent). The token is shown once.

Related skills: `adhara-setup` (install / connect), `adhara-ship-app` (build and iterate on an app), `adhara-run-program`
(one-off scripts), `adhara-debug-site` (something is broken).
