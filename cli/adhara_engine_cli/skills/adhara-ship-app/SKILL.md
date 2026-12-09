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

## 3. Change a running app

1. `read_source` (CLI: `site source T/W/S -o ./dir`) to get the current files.
2. Edit them.
3. Send the **complete** file set again (`deploy_app` with the same slug, `push_source`,
   or `site push T/W/S ./dir`). Each push replaces the whole source. If you omit
   `runtime` and include no Dockerfile, the engine reuses the previously generated one.
4. If the new version misbehaves: `rollback_site` / `site rollback T/W/S` — redeploys
   the previous image in seconds, no rebuild.

## Report back

Tell the user the site path, URL (`http://SLUG.WORKSPACE.TENANT.localhost` on a local
engine, or `http://localhost:HOST_PORT`), what changed, and how to roll back.
