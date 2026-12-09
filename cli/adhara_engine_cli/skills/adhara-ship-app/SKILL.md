---
name: adhara-ship-app
description: Build a small web app, API, tool or static site and deploy it to Adhara Engine from files — no git repo needed — then iterate on it (edit, push, roll back). Use when the user asks to "deploy this", "host this tool", "spin up another instance", "make a quick app/dashboard/API on the engine", or to change code of an app already running on the engine.
---

# Shipping an app to Adhara Engine

One call creates-or-updates the site and deploys it: MCP `deploy_app`, or
`adhara-engine app up TENANT/WORKSPACE SLUG DIR` on the CLI.

## 1. Write the program

- It **must listen on `$PORT`** on all interfaces (`0.0.0.0`). Default port is 8080
  (`container_port` / `--port` to change). It must answer `GET /` (or set
  `health_check_path` / `--health`).
- Choose a `runtime` unless you include your own `Dockerfile`:
  - `python` — python:3.12-slim; installs `requirements.txt`; default start runs the
    first of `main.py`, `app.py`, `server.py`, `run.py` (pass a start command for
    `uvicorn`/`gunicorn`).
  - `node` — node:22-alpine; `npm install`; default `npm start` (if package.json has a
    start script) or the first of `index.js`, `server.js`, `main.js`, `app.js`.
  - `static` — nginx serving the files (SPA fallback to `index.html`); no start command.
  - `shell` — alpine with bash/curl/jq; default `sh main.sh` or `sh run.sh`.
- Prefer the standard library or few dependencies; builds are faster.
- Keeping data (uploads, a SQLite file)? Only mounted folders survive redeploys: after the
  first deploy, `mount_storage` a volume (`list_storage`/`add_storage` kind `volume`) at e.g.
  `/app/data`, and have the app read the path from `$STORAGE_<NAME>_PATH`. For S3/GCS buckets
  use mode `env` and the SDK (`AWS_*` / `GOOGLE_APPLICATION_CREDENTIALS` are set for you).
- No secrets in files. Pass config with `env` (`deploy_app`) / `-e KEY=V` (CLI) or `set_env`.

## 2. Deploy

MCP:
```json
deploy_app {"workspace": "acme/tools", "slug": "invoice-parser",
  "files": [{"path": "app.py", "content": "..."}, {"path": "requirements.txt", "content": "fastapi\nuvicorn\n"}],
  "runtime": "python", "start_command": "uvicorn app:app --host 0.0.0.0 --port $PORT"}
```
CLI:
```bash
adhara-engine app up acme/tools invoice-parser ./invoice-parser -r python \
  -s 'uvicorn app:app --host 0.0.0.0 --port $PORT' -e MODE=prod
```

Slugs: lowercase letters, digits, dashes. **Another instance** of the same tool = same
files under a new slug (and different env if needed).

Read the result: `pipeline.status` must be `succeeded`. If a stage failed, its
`logs_tail` says why (usually a build error or the app not listening on `$PORT`) —
fix and redeploy. Then verify it responds: `exec_in_site` with a request to
`localhost:$PORT` (python images have no curl: use
`python -c "import urllib.request,os;print(urllib.request.urlopen('http://localhost:'+os.environ['PORT']).read())"`)
or `get_logs`.

## Or: deploy an existing image

When the tool is already published as a container image, skip the files:

```json
deploy_app {"workspace": "acme/tools", "slug": "metabase-2", "image": "metabase/metabase:v0.50.0",
  "container_port": 3000, "health_check_path": "/api/health", "env": {"MB_DB_TYPE": "h2"}}
```
```bash
adhara-engine app up acme/tools metabase-2 -i metabase/metabase:v0.50.0 -p 3000 --health /api/health
```

- `container_port` must match what the image listens on (check its docs; it is not
  always 8080). The engine also sets `$PORT` to it.
- Each deploy re-pulls the tag; `deploy_site` on the site picks up a new push to the same
  tag. Deployments record the digest, so `rollback_site` returns to the exact image.
- Private image? Check `list_registry_logins` for the registry host (`ghcr.io`,
  `docker.io`, ...). If missing, the build stage fails with "add a login"; ask the user to
  run `adhara-engine registry login HOST -u USER --password-stdin -w T/W` (or give you a
  read-only token for `set_registry_login`).

## 3. Change a running app

For image-based sites: deploy a new image tag with `deploy_app` (same slug, new
`image`), or `deploy_site` to re-pull the current tag. For file-based sites:

1. `read_source` (CLI: `site source T/W/S -o ./dir`) to get the current files.
2. Edit them.
3. Send the **complete** file set again (`deploy_app` with the same slug, `push_source`,
   or `site push T/W/S ./dir`). Each push replaces the whole source. If you omit
   `runtime` and include no Dockerfile, the engine reuses the previously generated one.
4. A new version that doesn't answer its health check never takes over: the deploy
   fails with the reason and the previous version keeps serving. If it runs but
   misbehaves: `rollback_site` / `site rollback T/W/S` — puts the previous release's
   image and config back in seconds, no rebuild (`list_releases` shows the versions;
   `restore_env=False` / `--keep-env` keeps today's env vars).

## Report back

Tell the user the site path, the `url` the engine returned (`SLUG.WORKSPACE.TENANT.<platform
domain>` — `.localhost` on a laptop, e.g. `.203.0.113.7.sslip.io` on a server; the host
port also works), what changed, and how to roll back. If they want it on their own
domain, use `add_domain` and hand them the DNS records it returns.
