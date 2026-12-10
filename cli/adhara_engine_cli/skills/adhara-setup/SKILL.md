---
name: adhara-setup
description: Install Adhara Engine on a server or laptop and connect this machine to it — create the tenant, workspace and a scoped AI token, save a CLI profile, install the Claude Code skills and MCP server, and set up site hostnames and custom domains. Use when the user wants to set up, install, connect to or onboard onto an Adhara Engine, when `adhara-engine` says it isn't configured or the token is rejected, or when sites aren't reachable by hostname.
---

# Setting up Adhara Engine

Three stages. Skip any that are already done — check first with
`adhara-engine whoami` (works → stage 3 is done; go straight to deploying).

## 1. Install the engine (if there isn't one)

| Where | Command (run from the repo root) |
|---|---|
| Laptop / dev box | `make init` (core, token auth) — engine at `http://localhost` |
| AWS EC2 | `bash scripts/deploy_aws.sh` |
| GCP Compute Engine | `bash scripts/deploy_gcp.sh` |
| DigitalOcean Droplet | `bash scripts/deploy_digitalocean.sh` |
| An existing Ubuntu server (run on the server) | `bash scripts/deploy_ubuntu.sh` |

The cloud scripts are interactive and create billable resources: **the user runs
them**, not you, unless they explicitly ask. At the end they offer to run stage 3
automatically. Ask the user whether they have a domain; it changes stage 2.

## 2. Site hostnames and domains

Every site gets `SITE.WORKSPACE.TENANT.<PLATFORM_DOMAIN>`. Set on the web UI's Setup page,
with `PATCH /api/v1/platform/config` (platform admin), or in the engine's `.env` (the deploy
scripts do this for you; saved values override `.env`):

| Setting | Meaning |
|---|---|
| `PLATFORM_DOMAIN` | `localhost` on a laptop; `<IP>.sslip.io` on a server with no domain (works with no DNS); or a domain the user owns |
| `SITES_HTTPS` | `true` to get Let's Encrypt certificates for site hostnames (needs a real domain and `ACME_EMAIL`) |
| `ENGINE_PUBLIC_IP` | the server's IP — used in the DNS records shown for custom domains |

A real `PLATFORM_DOMAIN` needs a **wildcard DNS record**: `*.example.com A <server IP>`
(plus `example.com` for the dashboard). After changing `.env`, on the server:
`docker compose up -d api worker` then redeploy or restart sites.

`GET /api/v1/engine/info` (no auth) shows the live values; `setup` checks them and
warns when the engine is remote but still on `localhost`.

## 3. Connect this machine: `adhara-engine setup`

(Prefer the browser? The dashboard's **Setup** page at `ENGINE_URL/setup` does stages 2–3
for people: domain + DNS check, tenant, workspace, a scoped token, and prints
`adhara-engine login --url … --token … --workspace T/W --claude` to connect a machine.
Point the user there when they'd rather click than run commands.)

One command creates (or reuses) the tenant and workspace, mints a scoped **agent**
token for the workspace, saves it as the current CLI profile with that default
workspace, installs these skills, registers the MCP server with Claude Code, and
deploys and deletes a tiny test app to prove it works.

Install the CLI first if `adhara-engine` is missing: `make install` or
`pip install ./cli` (from the repo).

It needs a platform-admin token **once**. Pick the option that fits:

```bash
# engine on this machine (reads ./.env, runs `make token` if needed)
make setup                          # = adhara-engine setup --url http://localhost --admin-token-file .env

# remote engine you can SSH into — the token is read from the server's .env
adhara-engine setup --url http://203.0.113.7 --ssh ubuntu@203.0.113.7 --ssh-key ~/.ssh/key.pem

# you were given the admin token
ADHARA_ADMIN_TOKEN=ae_live_... adhara-engine setup --url https://engine.example.com
```

Running it yourself (no TTY) → it is non-interactive; pass what you know:

```bash
adhara-engine --json setup -y --url URL --ssh USER@HOST \
  --tenant acme --email ops@acme.com --workspace tools
```

Useful flags: `--preset deployer|runner|agent|viewer`, `--allow-registry-logins`
(token can store private registry logins), `--registry HOST --registry-user U`
(password from `$ADHARA_REGISTRY_PASSWORD`), `--no-claude`, `--no-smoke-test`,
`--keep-test-app`, `--profile-name NAME`, `--new-token`. Re-running is safe: it
reuses the tenant, workspace and saved token.

Never ask the user to paste the admin token into chat if `--ssh` or
`--admin-token-file` can fetch it. The admin token is saved as profile `admin`
(skip with `--no-save-admin`); day-to-day work uses the scoped profile.

## Verify and hand over

```bash
adhara-engine whoami            # identity, scopes, default workspace
adhara-engine profile list      # saved connections (current marked)
```

After `setup` registers the MCP server, Claude Code needs a restart (or `/mcp`)
to load it. Tell the user: engine URL, tenant/workspace, profile name, the site
hostname pattern, whether the smoke test passed, and any DNS warning `setup` printed.

## Troubleshooting

- `Can't reach URL/health` → engine not up yet or firewall; on the server
  `docker compose ps`. New HTTPS domains can take a few minutes for the certificate.
- `401` → wrong or revoked token: `adhara-engine setup --new-token`.
- Smoke test deploys but the URL doesn't answer → `PLATFORM_DOMAIN` is `localhost` on a
  remote engine, or the wildcard DNS record is missing (see stage 2). The host port works meanwhile.
- Several engines → one profile each (`--profile-name prod`), switch with
  `adhara-engine profile use prod` or `-P prod`.

Next: `adhara-ship-app` to deploy something, `adhara-engine` for day-to-day operations.
