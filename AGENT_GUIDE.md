# Adhara Engine — AI Agent Integration Guide

> **Purpose**: This document gives an AI agent everything it needs to programmatically create tenants, workspaces, sites, and deploy applications through the Adhara Engine API. No codebase scanning required.

> **Not connected yet?** `adhara-engine setup --url ENGINE_URL` (or `make setup` on the
> engine's own machine) creates a tenant, workspace and scoped AI token, saves a CLI
> profile, installs the Claude skills and registers the MCP server — see
> [Account setup](#account-setup). Check an existing connection with `adhara-engine whoami`.

> **Fastest path for AI assistants:** use the MCP server (`adhara-engine mcp`) or the
> CLI's agent commands (`app up`, `site push`, `run`, `site rollback`, `site exec`) —
> see [AI-native workflows](#ai-native-workflows). Claude Code skills live in
> `cli/adhara_engine_cli/skills/` (`adhara-engine claude install`).

---

## Quick Start

```bash
# Base URL
ENGINE_URL="http://localhost:8000"

# Auth: either an API token or OIDC JWT
AUTH="Authorization: Bearer ae_live_xxx"

# 1. Create tenant
TENANT=$(curl -s -X POST "$ENGINE_URL/api/v1/tenants" \
  -H "$AUTH" -H "Content-Type: application/json" \
  -d '{"name":"Acme Corp","slug":"acme","owner_email":"admin@acme.com","plan":"pro"}')
TENANT_ID=$(echo $TENANT | jq -r '.id')

# 2. Create workspace
WORKSPACE=$(curl -s -X POST "$ENGINE_URL/api/v1/tenants/$TENANT_ID/workspaces" \
  -H "$AUTH" -H "Content-Type: application/json" \
  -d '{"name":"Production","slug":"production"}')
WORKSPACE_ID=$(echo $WORKSPACE | jq -r '.id')

# 3. Create site
SITE=$(curl -s -X POST "$ENGINE_URL/api/v1/workspaces/$WORKSPACE_ID/sites" \
  -H "$AUTH" -H "Content-Type: application/json" \
  -d '{"name":"My App","slug":"my-app","source_type":"docker_image","source_url":"myapp:latest","container_port":3000}')
SITE_ID=$(echo $SITE | jq -r '.id')

# 4. Set env vars
curl -s -X PUT "$ENGINE_URL/api/v1/sites/$SITE_ID/env" \
  -H "$AUTH" -H "Content-Type: application/json" \
  -d '{"vars":[{"key":"DATABASE_URL","value":"postgres://..."},{"key":"SECRET_KEY","value":"xxx"}]}'

# 5. Deploy
curl -s -X POST "$ENGINE_URL/api/v1/sites/$SITE_ID/deploy" \
  -H "$AUTH" -H "Content-Type: application/json" -d '{}'
# Returns 202 with pipeline_run_id

# 6. Check status
curl -s "$ENGINE_URL/api/v1/sites/$SITE_ID/status" -H "$AUTH"
```

---

## API Reference

### Authentication

Two methods (check `Authorization` header):

| Method | Format | Use Case |
|--------|--------|----------|
| API Token | `Bearer ae_live_{random}` | Scripts, CI/CD, service accounts |
| OIDC JWT | `Bearer eyJ...` | Browser users via Logto/Zitadel |

In dev mode (no auth configured), requests work without a token.

### Base URL

All endpoints are prefixed with `/api/v1`. Health check is at `/health`.

---

### Tenants

Tenants are the top-level organizational unit.

| Method | Path | Purpose |
|--------|------|---------|
| `POST` | `/tenants` | Create tenant |
| `GET` | `/tenants` | List all tenants |
| `GET` | `/tenants/{tenant_id}` | Get tenant |
| `PATCH` | `/tenants/{tenant_id}` | Update tenant |
| `DELETE` | `/tenants/{tenant_id}` | Delete tenant (cascades) |

**Create tenant request:**
```json
{
  "name": "Acme Corp",
  "slug": "acme",
  "owner_email": "admin@acme.com",
  "plan": "free"
}
```

**Plans:** `free`, `starter`, `pro`, `enterprise`

**Response includes:** `id` (UUID), `name`, `slug`, `plan`, `owner_email`, `created_at`

---

### Workspaces

Workspaces group sites within a tenant. A workspace can optionally link to an Adhara Web instance.

| Method | Path | Purpose |
|--------|------|---------|
| `POST` | `/tenants/{tenant_id}/workspaces` | Create workspace |
| `GET` | `/tenants/{tenant_id}/workspaces` | List workspaces |
| `GET` | `/workspaces/{workspace_id}` | Get workspace |
| `PATCH` | `/workspaces/{workspace_id}` | Update workspace |
| `DELETE` | `/workspaces/{workspace_id}` | Delete workspace (cascades) |

**Create workspace request:**
```json
{
  "name": "Production",
  "slug": "production",
  "adhara_api_url": "https://app.adhara.app",
  "adhara_api_key": "optional-api-key"
}
```

---

### Sites

Sites are individual deployed applications (containers).

| Method | Path | Purpose |
|--------|------|---------|
| `POST` | `/workspaces/{workspace_id}/sites` | Create site |
| `GET` | `/workspaces/{workspace_id}/sites` | List sites |
| `GET` | `/sites/{site_id}` | Get site details |
| `PATCH` | `/sites/{site_id}` | Update site |
| `DELETE` | `/sites/{site_id}` | Delete site |

**Create site request:**
```json
{
  "name": "My App",
  "slug": "my-app",
  "source_type": "git_repo",
  "source_url": "https://github.com/org/repo.git",
  "dockerfile_path": "Dockerfile",
  "container_port": 3000,
  "deploy_target": "local",
  "health_check_path": "/health",
  "health_auto_remediate": true,
  "custom_domains": ["app.example.com"]
}
```

**Source types:**

| Type | `source_url` value | Description |
|------|-------------------|-------------|
| `git_repo` | `https://github.com/org/repo.git` | Clones and builds Dockerfile |
| `docker_image` | `myapp:latest` | Uses a local Docker image |
| `docker_registry` | `registry.example.com/myapp:v1` | Pulls from remote registry |
| `upload` | — | Upload tarball via separate endpoint |

**Deploy targets:** `local` (default), `cloud_run`, `aws_ecs`, `azure_container`, `kubernetes`

**Important fields:**

| Field | Default | Description |
|-------|---------|-------------|
| `container_port` | `3000` | Port the app listens on inside the container |
| `host_port` | auto-assigned | External port (allocated from 4001-5000 pool) |
| `dockerfile_path` | `Dockerfile` | Path to Dockerfile relative to repo root |
| `build_command` | — | Optional custom build command |
| `git_branch` | `main` | Branch to build from |
| `auto_deploy` | `false` | Enable webhook-triggered deploys |

---

### Environment Variables

| Method | Path | Purpose |
|--------|------|---------|
| `GET` | `/sites/{site_id}/env` | Get all env vars |
| `PUT` | `/sites/{site_id}/env` | Set env vars (bulk) |
| `DELETE` | `/sites/{site_id}/env/{key}` | Remove single var |

**Set env vars request** (merged into existing vars; `scope` defaults to `runtime`):
```json
{
  "vars": [
    {"key": "DATABASE_URL", "value": "postgres://user:pass@host/db"},
    {"key": "DEBUG", "value": "false", "scope": "runtime"},
    {"key": "PUBLIC_API_URL", "value": "https://api.example.com", "scope": "build"}
  ]
}
```

The response (and `GET`) is `{"runtime_env": {...}, "build_env": {...}}`.

- `runtime` scope — injected into the running container (restart the site to apply)
- `build` scope — available during Docker build (as ARGs; redeploy to apply)

---

### Deployments

| Method | Path | Purpose |
|--------|------|---------|
| `POST` | `/sites/{site_id}/deploy` | Trigger deployment (returns 202) |
| `POST` | `/sites/{site_id}/stop` | Stop container |
| `POST` | `/sites/{site_id}/restart` | Restart from the current image (no rebuild) |
| `GET` | `/sites/{site_id}/releases` | Release history: what each version changed, which can be rolled back to |
| `GET` | `/sites/{site_id}/rollback/preview` | What a rollback would change, without doing it |
| `POST` | `/sites/{site_id}/rollback` | Put an earlier release back (see below) |
| `GET`/`PUT` | `/sites/{site_id}/retention` | Release cleanup policy for the site and what it keeps (see below) |
| `POST` | `/sites/{site_id}/retention/run` | Clean up old releases now (`{"dry_run": true}` to preview) |
| `POST` | `/sites/{site_id}/releases/{version}/pin` | Pin (`{"pinned": true}`) or unpin a release |
| `POST` | `/sites/{site_id}/exec` | Run a command in the live container (see below) |
| `GET` | `/sites/{site_id}/status` | Container status |
| `GET` | `/sites/{site_id}/logs?tail=100` | Container logs |
| `GET` | `/sites/{site_id}/deployments` | Deployment history |

**Deploy request (optional body):**
```json
{
  "synchronous": false
}
```

Returns `202 Accepted` with `pipeline_run_id` for async tracking.

**Site statuses:** `stopped`, `building`, `deploying`, `running`, `error`

**Deployment statuses:** `queued`, `building`, `pushing`, `deploying`, `live`, `failed`, `rolled_back`

---

### Pipelines (async deploy tracking)

| Method | Path | Purpose |
|--------|------|---------|
| `GET` | `/sites/{site_id}/pipelines` | List pipeline runs |
| `GET` | `/pipelines/{pipeline_run_id}` | Get pipeline with stages |
| `POST` | `/pipelines/{pipeline_run_id}/cancel` | Cancel running pipeline |
| `POST` | `/pipelines/{pipeline_run_id}/retry` | Retry failed pipeline |

---

### Ports

| Method | Path | Purpose |
|--------|------|---------|
| `GET` | `/ports` | View port allocation table |
| `PATCH` | `/sites/{site_id}/ports` | Update port assignments |

Host ports are auto-assigned from the range 4001-5000.

---

## AI-native workflows

These endpoints let an AI assistant (or any script) ship and change software without a git
repository, roll back, inspect running containers and run small programs.

### Account setup

```bash
adhara-engine setup --url https://engine.example.com --ssh ubuntu@203.0.113.7   # admin token read from the server's .env
ADHARA_ADMIN_TOKEN=ae_live_... adhara-engine --json setup -y --url URL \
  --tenant acme --email ops@acme.com --workspace tools [--preset agent] [--allow-registry-logins]
```

Steps: health + `engine/info` → admin token → tenant → workspace → scoped token (saved as
the current profile, default workspace `tenant/workspace`) → hostname/DNS check → optional
registry login → Claude skills + `claude mcp add` → smoke-test deploy. Re-runs reuse what
exists. Profiles live in `~/.config/adhara-engine/config.json` (mode 0600):
`adhara-engine profile list|use|remove`, `-P NAME` per command, env `ADHARA_ENGINE_PROFILE`.

The web UI has the same flow at `/setup`. Engine-wide hostname settings (saved in the
database, overriding `.env`; platform admin only):

```
GET   /api/v1/platform/config      → {platform_domain, engine_public_ip, sites_https, registry_host,
                                       site_hostname_pattern, sources: {key: "saved"|"env"}, running_sites}
PATCH /api/v1/platform/config      {"platform_domain": "apps.example.com", "engine_public_ip": "203.0.113.7",
                                    "sites_https": true}   or {"reset": ["platform_domain"]}
GET   /api/v1/platform/dns-check?domain=apps.example.com   → does *.domain resolve to this engine?
POST  /api/v1/platform/apply-routing   → restart running sites so they use the current settings
```

### Engine info and identity

- `GET /api/v1/engine/info` (no auth) → `{name, version, platform_domain,
  site_hostname_pattern, sites_https, public_ip, features, token_presets, custom_domain_dns}`.
- `GET /api/v1/me` → `{sub, email, name, auth, token_id, token_name, scopes, memberships}` —
  works for scoped tokens, so an agent can see what it may touch.

### Resolve slug paths

`GET /api/v1/resolve?path=tenant/workspace/site` → `{tenant_id, workspace_id, site_id, ...}`.
Checks view permission on the resolved resource only, so scoped tokens can use slug paths.
Unknown or invisible paths return 404.

### Upload source (no git needed)

| Method | Path | Purpose |
|--------|------|---------|
| `PUT` | `/workspaces/{ws_id}/apps/{slug}` | Create-or-update a site from files **or an image** and deploy — one call |
| `POST` | `/sites/{site_id}/source/files` | Replace a site's source with JSON files (+ deploy) |
| `POST` | `/sites/{site_id}/source` | Same, multipart `archive` (tar / tar.gz / zip) |
| `GET` | `/sites/{site_id}/source` | List stored uploads (last 10 kept) |
| `GET` | `/sites/{site_id}/source/files?path=&upload_id=` | Read files back (edit → push loop) |

```json
PUT /api/v1/workspaces/{ws_id}/apps/hello
{
  "files": [
    {"path": "app.py", "content": "..."},
    {"path": "logo.png", "content": "<base64>", "encoding": "base64"},
    {"path": "run.sh", "content": "...", "executable": true}
  ],
  "runtime": "python",              // python | node | static | shell — only if no Dockerfile
  "start_command": "python app.py", // optional; sensible defaults per runtime
  "container_port": 8080,           // the program must listen on $PORT
  "env": {"GREETING": "hi"},        // optional runtime vars (merged)
  "deploy": true
}
→ {"site_id", "created", "pipeline_run_id", "hostname", "host_port", "upload": {...}}
```

To run an existing image instead, send `{"image": "ghcr.io/org/app:1.2", "container_port": 3000}`
in place of `files`/`runtime`/`start_command`; the site becomes `docker_registry`.

Each push replaces the whole source. If the upload has no Dockerfile and no `runtime` is
given, the engine reuses the Dockerfile it generated for the previous upload, so an
"edit one file and push again" loop needs no extra fields. Limits (env-configurable):
25 MB packed, 200 MB unpacked, 5000 files; symlinks and `..` paths are rejected.

### Container registries (private images)

Sites with `source_type` `docker_registry` (pulled on every deploy, so `:latest` picks up
new pushes) or `docker_image` (pulled only if missing locally), rollbacks, restarts and
jobs all pull through stored registry logins. Each pulled image is recorded by digest
(`repo@sha256:...`), so a rollback redeploys exactly what ran — even if the tag moved
or the local copy was pruned. Registry images are not mirrored into the engine's own
registry.

| Method | Path | Purpose |
|--------|------|---------|
| `PUT` | `/workspaces/{ws_id}/registry-credentials` | Add/replace a login for one workspace (`workspace:update`) |
| `GET` | `/workspaces/{ws_id}/registry-credentials` | Logins that apply (own + inherited tenant-wide) |
| `DELETE` | `/workspaces/{ws_id}/registry-credentials/{host}` | Remove |
| `PUT`/`GET`/`DELETE` | `/tenants/{tenant_id}/registry-credentials[/{host}]` | Same, shared by all workspaces (`tenant:update`) |

```json
PUT /api/v1/workspaces/{ws_id}/registry-credentials
{"registry": "ghcr.io", "username": "my-bot", "password": "<read-only token>", "verify": true}
```

`verify` performs a `docker login` first and rejects bad credentials (422). The
password is encrypted with `ENGINE_SECRET_KEY` and never returned. A workspace login
wins over a tenant-wide one for the same host. Hosts: `docker.io` (Docker Hub; aliases
like `index.docker.io` are normalized), `ghcr.io`, `registry.gitlab.com`,
`<account>.dkr.ecr.<region>.amazonaws.com` (username `AWS`, password from
`aws ecr get-login-password` — expires after 12h), `<region>-docker.pkg.dev` (username
`_json_key`, password = service-account JSON), or any self-hosted `host:port`.

A pull without a matching login fails the build stage with a message naming the
`registry login` command to run.

### Releases and rollback

Every deployment is a **release** with a version number: a build, a config change
(env vars + restart), or a rollback. Each release records the image digest *and* the
config it ran with (container port, health check path, runtime env vars).

**Deploys are health-gated.** A new release starts next to nothing: the engine stops the
current container (keeping it), starts the new one and waits up to
`DEPLOY_HEALTH_TIMEOUT` seconds (default 60; `0` = only check it stays up) for any
HTTP response below 500 on the health check path. If it never answers or exits, the new
container is removed and the previous one is started again — the site keeps serving the
old release, the pipeline/restart fails with the reason, and the release is marked
`failed`. Expect a few seconds of downtime during the switch.

`GET /sites/{site_id}/releases` lists releases newest first: `status` (`live`,
`rolled_back` = a previous release, `failed`), `trigger` (`build`, `restart`, `rollback`,
`deploy`), `restored_from_version`, `image`, `image_available` (`local` / `registry` /
`missing`), `env_changes` (names added/removed/changed vs the release before — never
values), `can_rollback` and `error`.

`GET /sites/{site_id}/rollback/preview?version=3&restore_env=true` returns `current`,
`target`, `changes` (image, port, health path, env names, source) and `warnings` (for
example git auto-deploy would redeploy the branch on the next push).

`POST /sites/{site_id}/rollback` with `{}` (previous good release with a different
image), `{"version": 3}` or `{"deployment_id": "..."}`, plus `"restore_env": false` to keep
today's env vars (a rotated secret, say) and only roll back the code. It starts the old
image without rebuilding, restores that release's config, points uploaded-source sites
back at that version's source, and returns `pipeline_run_id` with the same `changes` and
`warnings`. Restoring env needs `site:env` as well as `site:deploy`. Rolling back to the
live release or to a release that never ran returns 409. A rollback is itself a new
release, so it can be undone the same way.

The health monitor restarts a site after 3 failed checks, rolls it back to the previous
release after 5 and alerts after 10.

### Release cleanup (retention)

Each release keeps its image so it can be rolled back to. A retention policy decides how
many stay; the rest are **cleaned up** hourly and after each successful deploy: their
image is deleted from the engine (and from the engine's own registry, followed by
registry garbage collection when no pipeline is running), their uploaded source is
deleted if nothing else uses it, and the release gets `pruned_at` — its history row,
logs and config stay, but it can no longer be rolled back to.

| Setting | Default | Keeps |
|---|---|---|
| `enabled` | `true` | — (`false` keeps everything) |
| `keep_last` | 10 | the newest N releases (at least 1) |
| `keep_within_days` | 0 | every release from the last N days (0 = off) |
| `keep_daily` | 7 | the newest release of each of the last N days that had one |
| `keep_weekly` | 4 | ... of each of the last N ISO weeks that had one |
| `keep_monthly` | 3 | ... of each of the last N months that had one |
| `max_age_days` | 0 | caps the date rules: older releases are only kept by `keep_last` or a pin (0 = no cap) |

A release is kept if any rule keeps it. The live release, pinned releases and releases
still deploying are always kept; failed releases never are. Days are UTC. An image
shared with a kept release (restarts reuse the image) is not deleted.

- `GET/PUT /platform/retention` — the platform default (`{"policy": {...}, "replace": false}`;
  `PUT` needs `platform:settings`). `POST /platform/retention/run` cleans up every site.
- `GET /sites/{id}/retention` — the effective policy, where each value comes from
  (`site` / `platform` / `default`), and every release's `keep`, `reasons` and
  `will_clean`. `PUT` with `{"override": {"keep_last": 5}}` sets site overrides
  (`{"override": null}` = follow the platform). Needs `site:update`.
- `GET /sites/{id}/releases` also returns `pinned`, `pruned_at` and `retention` per release.
- Registry cleanup uses `REGISTRY_API_URL` (default `http://registry:5000`) and
  `REGISTRY_USERNAME` / `REGISTRY_PASSWORD` when the registry requires a login.

### Storage (volumes, host folders, S3, GCS)

A **storage connection** belongs to a workspace (or, created under the tenant, to every
workspace of it). Sites **mount** connections.

| Kind | Config | Credentials |
|---|---|---|
| `volume` | — (Docker volume `ae-storage-<id>`, created on first use) | — |
| `host_path` | `path`, inside `STORAGE_HOST_ROOTS` (platform admins only) | — |
| `s3` | `bucket`, `prefix`, `region`, `endpoint`, `provider` (AWS, Cloudflare, Minio, Wasabi, DigitalOcean, Backblaze, GCS, Ceph, Other), `cache_mode` | `access_key_id` + `secret_access_key`, or none = the host's IAM role |
| `gcs` | `bucket`, `prefix`, `project_number`, `cache_mode` | `service_account_json`, or none = the host's identity |

- `GET /storage/capabilities` — kinds available here, allowed host folders, and whether
  the rclone plugin (bucket folder mounts) is installed.
- `GET/POST /workspaces/{id}/storage`, `GET/POST /tenants/{id}/storage` — list (a workspace
  also sees tenant-wide ones, `inherited: true`) / create `{"name", "kind", "config",
  "credentials", "check": true}`. Needs `workspace:update` / `tenant:update`.
- `GET/PATCH/DELETE /storage/{id}` — `PATCH` merges `config`, replaces `credentials`
  (`{}` = forget them). `DELETE` refuses (409) while a site mounts it;
  `?delete_data=true` also deletes a volume. Buckets and host folders are never touched.
- `POST /storage/{id}/check` — lists the bucket / checks the volume or folder.
- `GET /sites/{id}/mounts` — each mount with `env_vars` and `applied` (false until the
  site restarts or deploys).
- `POST /sites/{id}/mounts` `{"storage": "<name or id>", "mode": "mount"|"env",
  "mount_path": "/app/data", "sub_path": "", "read_only": false, "env_prefix": null,
  "standard_env": false, "restart": false}` — `site:update` (+ `site:restart` with `restart`).
  `DELETE /sites/{id}/mounts/{mount_id}?restart=true` detaches it; data is kept.

Mode `mount` puts files at `mount_path` (not under `/proc`, `/etc`, `/usr`, …) and sets
`<PREFIX>_PATH`. Volumes use Docker's volume sub path; host folders are bind mounts; buckets
use the rclone volume plugin (`make storage-plugin` / `scripts/install-storage-plugin.sh`
on the engine host; without it bucket mounts are refused with 422). Mode `env` (buckets
only) sets `<PREFIX>_BUCKET`, `_PREFIX`, and for S3 `_PROVIDER`, `_REGION`, `_ENDPOINT`,
`_ACCESS_KEY_ID`, `_SECRET_ACCESS_KEY`, for GCS `_CREDENTIALS_FILE` (a read-only key file at
`/run/adhara/storage/…`) and `_PROJECT_NUMBER`; `standard_env` also sets `AWS_*` /
`GOOGLE_APPLICATION_CREDENTIALS`. `<PREFIX>` defaults to `STORAGE_<NAME>`. The site's own
env vars win over these.

Storage problems (missing plugin, a host folder no longer allowed) fail the deploy before
the running release is stopped. Rollbacks keep today's mounts. Preview deployments and
jobs get no mounts.

### Exec

`POST /sites/{site_id}/exec` with `{"command": ["ls", "-la"] | "sh string", "timeout": 30,
"workdir": null, "user": null}` → `{"exit_code", "output", "truncated"}`. Max 300s, output
capped at 64 KB. Changes made this way are lost on the next deploy.

### Jobs — run a program once

| Method | Path | Purpose |
|--------|------|---------|
| `POST` | `/workspaces/{ws_id}/jobs` | Start a job (optionally wait up to 120s) |
| `GET` | `/workspaces/{ws_id}/jobs` | Recent jobs |
| `GET` | `/jobs/{job_id}?wait=60` | Status/logs; long-polls with `wait` |
| `POST` | `/jobs/{job_id}/cancel` | Cancel |

```json
POST /api/v1/workspaces/{ws_id}/jobs
{
  "files": [{"path": "main.py", "content": "print(2**100)"}],  // or "image": "alpine:3.20"
  "runtime": "python",
  "command": ["python", "main.py"],
  "env": {}, "timeout_seconds": 300, "memory_mb": 512, "cpus": 1.0,
  "network": true,   // false = no network at all
  "wait": 60
}
→ {"id", "status": "pending|building|running|succeeded|failed|timed_out|cancelled",
   "exit_code", "logs", "build_logs", "error", ...}
```

Jobs run in a throwaway container with memory/CPU/PID limits, on the default bridge
network (never the engine's internal network), and are removed afterwards with their image.

### MCP server and CLI

```bash
pip install -e cli/                    # installs `adhara-engine` (includes the MCP server)
adhara-engine login --url http://localhost:8000 --token ae_live_...
adhara-engine claude install           # Claude Code skills + `claude mcp add adhara-engine`
adhara-engine mcp                      # stdio MCP server (what Claude Code launches)
adhara-engine mcp --http --port 8765   # streamable HTTP at http://127.0.0.1:8765/mcp
adhara-engine mcp --read-only          # only tools that change nothing
```

MCP tools: `engine_overview`, `list_sites`, `get_site`, `get_logs`, `get_pipeline`,
`read_source`, `get_env` (values masked unless `reveal`), `get_job`, `list_jobs`,
`list_registry_logins`, `deploy_app` (files or image), `push_source`, `set_registry_login`,
`remove_registry_login`, `create_site`, `deploy_site`, `list_releases`, `rollback_site`
(`preview_only`, `restore_env`), `get_cleanup_policy`, `set_cleanup_policy`, `cleanup_releases`,
`pin_release`, `list_storage`, `add_storage`, `update_storage`, `check_storage`,
`remove_storage`, `list_mounts`, `mount_storage`, `unmount_storage`, `restart_site`,
`stop_site`, `set_env`, `exec_in_site`, `run_program`, `cancel_job`, `list_domains`,
`add_domain`, `verify_domain`, `remove_domain`. Tools that take `workspace` default to the
profile's default workspace.

CLI equivalents (all accept `tenant/workspace/site` or UUIDs, wait for pipelines and exit
non-zero on failure; add `--json` for machine-readable output):

```bash
adhara-engine app up acme/tools hello ./hello -r python -s "python app.py" -e KEY=V
adhara-engine app up acme/tools grafana -i grafana/grafana:11.2.0 -p 3000 --health /api/health
echo "$TOKEN" | adhara-engine registry login ghcr.io -u my-bot --password-stdin -w acme/tools
adhara-engine registry logins -w acme/tools          # or --tenant acme for all workspaces
adhara-engine site push acme/tools/hello ./hello          # new version from a directory
adhara-engine site source acme/tools/hello -o ./hello     # download current source
adhara-engine site releases acme/tools/hello              # versions, what changed, rollback targets
adhara-engine site rollback acme/tools/hello [--version 3] [--keep-env] [-y]   # shows changes, asks
adhara-engine site retention acme/tools/hello [--set keep_last=5] [--inherit]   # cleanup policy + plan
adhara-engine site cleanup acme/tools/hello [--dry-run]      # clean up old releases now
adhara-engine site pin acme/tools/hello 12 [--unpin]           # never clean up v12
adhara-engine retention policy [--set keep_daily=14] [--reset]   # platform default
adhara-engine retention run [--dry-run]                       # all sites
adhara-engine storage capabilities                         # kinds, host folders, bucket plugin
adhara-engine storage list acme/tools
adhara-engine storage add acme/tools data --kind volume
adhara-engine storage add acme/tools media --kind s3 --bucket acme-media --region eu-west-1 --access-key-id AKIA…   # secret: prompt / $AWS_SECRET_ACCESS_KEY / --secret-access-key -
adhara-engine storage add acme/tools assets --kind gcs --bucket acme-assets --key-file sa.json
adhara-engine storage check acme/tools/media ; adhara-engine storage update acme/tools/media --cache-mode full
adhara-engine site mount acme/tools/hello data --at /app/data --sub-path hello --restart
adhara-engine site mount acme/tools/hello media --env --restart     # bucket credentials as env vars
adhara-engine site mounts acme/tools/hello ; adhara-engine site unmount acme/tools/hello /app/data --restart
adhara-engine storage remove acme/tools/data [--delete-data]
adhara-engine site exec acme/tools/hello -- ls -la /app   # exits with the command's code
adhara-engine run acme/tools -d ./script -r python -- python main.py
adhara-engine run acme/tools -i alpine:3.20 --no-network -- sh -c 'echo hi'
adhara-engine job list acme/tools ; adhara-engine job wait <id>
adhara-engine pipeline wait <pipeline_run_id>
```

Directory uploads skip `.git`, `node_modules`, virtualenvs, caches and secrets (`.env*`,
`*.pem`, `*.key`); add patterns in `.adharaignore`.

---

## Networking & Routing

### Container naming
```
ae-{tenant_slug}-{workspace_slug}-{site_slug}
```
Example: `ae-acme-production-my-app`

### Default hostname
```
{site_slug}.{workspace_slug}.{tenant_slug}.{PLATFORM_DOMAIN}
```
Example: `my-app.production.acme.localhost` (laptop), `my-app.production.acme.203.0.113.7.sslip.io`
(server without a domain), `my-app.production.acme.apps.example.com` (needs wildcard DNS
`*.apps.example.com`). `SITES_HTTPS=true` gets Let's Encrypt certificates for them. Deploy and
upsert responses include the full `url`.

### Custom domains
```
GET    /api/v1/sites/{id}/domains
POST   /api/v1/sites/{id}/domains            {"domain": "app.example.com"}
POST   /api/v1/sites/{id}/domains/{domain}/verify
DELETE /api/v1/sites/{id}/domains/{domain}
```
Adding returns `dns_records` to create (CNAME to the site hostname for subdomains, A to
`ENGINE_PUBLIC_IP` for apex domains, plus a TXT record), `url`, `applied` (routing updated on
the running container) and `note`. Domains are validated, lowercased and unique across sites.
Traefik gets a Let's Encrypt certificate once DNS points at the engine.

### Docker network
All containers join `adhara-engine-net` bridge network. Services can reach each other by container name.

### Direct port access
Every site is also accessible via its assigned host port: `localhost:{host_port}`

---

## Hierarchy & Cascade

```
Tenant (org)
  └── Workspace (environment/project)
        └── Site (deployed container)
              └── Deployment (version history)
```

Deleting a tenant cascades to all workspaces, sites, and deployments beneath it.

---

## RBAC & Permissions

Roles are hierarchical — a tenant_admin inherits workspace and site permissions.

| Scope | Roles |
|-------|-------|
| Platform | `platform_admin`, `platform_viewer` |
| Tenant | `tenant_owner`, `tenant_admin`, `tenant_member` |
| Workspace | `workspace_admin`, `workspace_deployer`, `workspace_viewer` |
| Site | `site_admin`, `site_deployer`, `site_viewer` |

Key permissions for deployment scripts: `SITE_CREATE`, `SITE_DEPLOY`, `SITE_ENV`, `SITE_UPDATE`, `WORKSPACE_CREATE`, `TENANT_CREATE`

Agent-related permissions: `site:exec` (run commands in a live container — tenant owner/admin,
workspace admin, site admin) and `workspace:run_jobs` (run one-off programs — tenant owner/admin,
workspace admin/deployer).

**API token scopes are enforced per resource.** A scope
`{"resource_type":"workspace","resource_id":"<uuid>","permissions":[...]}` grants those
permissions on that workspace and the sites in it only — and never more than the token's
owner has. Create one for an agent with:

```bash
adhara-engine token create claude-agent --workspace acme/production --preset agent --save
```

Presets: `viewer`, `deployer`, `runner` (jobs only), `agent` (deploy + exec + jobs).

---

## CLI Reference

If `adhara-engine` CLI is installed:

```bash
# Tenants
adhara-engine tenant create --name "Acme" --email owner@acme.com --plan pro
adhara-engine tenant list

# Workspaces
adhara-engine workspace create --tenant acme --name production
adhara-engine workspace list --tenant acme

# Sites
adhara-engine site create --workspace acme/production --name "My App" \
  --port 3000 --source git_repo --source-url https://github.com/org/repo.git
adhara-engine site deploy acme/production/my-app
adhara-engine site logs acme/production/my-app
adhara-engine site info acme/production/my-app
adhara-engine site stop acme/production/my-app
adhara-engine site restart acme/production/my-app
```

Slash notation: `{tenant}/{workspace}/{site}`

---

## Common Patterns

### Deploy a two-service app (frontend + backend)

```bash
# Create both sites in the same workspace
# Backend:
POST /workspaces/{ws_id}/sites
  {"name":"API","slug":"api","source_type":"git_repo","source_url":"...","container_port":8080}

# Frontend (reference backend by Engine hostname):
POST /workspaces/{ws_id}/sites
  {"name":"Web","slug":"web","source_type":"git_repo","source_url":"...","container_port":3000}

# Set frontend env to point to backend
PUT /sites/{frontend_id}/env
  {"vars":[{"key":"PUBLIC_API_URL","value":"http://api.{workspace}.{tenant}.localhost","scope":"build"}]}

# Deploy both
POST /sites/{backend_id}/deploy
POST /sites/{frontend_id}/deploy
```

### Link to Adhara Web

Set `adhara_api_url` and `adhara_api_key` on the workspace. Engine automatically injects `ADHARA_API_URL` into all site containers in that workspace.

### Git auto-deploy (webhooks)

```bash
PATCH /sites/{site_id}
{
  "auto_deploy": true,
  "git_branch": "main",
  "git_provider": "github"
}
```
Returns a `webhook_secret` — configure it in your GitHub repo settings.

---

## Environment Variables Injected by Engine

These are automatically available in every container:

| Variable | Value | Description |
|----------|-------|-------------|
| `ADHARA_API_URL` | From workspace config | Adhara Web API URL (if workspace is linked) |
| `ADHARA_PUBLIC_URL` | `http://localhost:{host_port}` | The site's own public URL |

---

## Key Files in This Repo

| File | Purpose |
|------|---------|
| `api/app/routers/tenants.py` | Tenant CRUD endpoints |
| `api/app/routers/workspaces.py` | Workspace CRUD endpoints |
| `api/app/routers/sites.py` | Site CRUD + env endpoints |
| `api/app/routers/deployments.py` | Deploy, stop, restart, logs, status |
| `api/app/services/container_manager.py` | Core deployment orchestration |
| `api/app/services/local_deploy.py` | Docker container lifecycle |
| `api/app/core/auth.py` | Token + OIDC authentication |
| `api/app/core/authorize.py` | RBAC permission checks |
| `api/app/models/` | SQLAlchemy models for all entities |
| `docker-compose.yml` | Full Engine stack (API, worker, Traefik, DB, Redis) |
| `traefik/traefik.yml` | Reverse proxy configuration |
| `cli/` | CLI tool source |

---

## Error Handling

All errors return JSON:
```json
{"detail": "Human-readable error message"}
```

| HTTP Code | Meaning |
|-----------|---------|
| 400 | Bad request (validation error) |
| 401 | Not authenticated |
| 403 | Insufficient permissions |
| 404 | Resource not found |
| 409 | Conflict (e.g., duplicate slug) |
| 422 | Validation error (Pydantic) |
| 500 | Internal server error |

---

*This guide is maintained for AI agent consumption. Last updated: 2026-03-16.*
