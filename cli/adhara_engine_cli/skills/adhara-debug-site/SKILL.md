---
name: adhara-debug-site
description: Diagnose and fix a site on Adhara Engine that is failing to build, crashing, unhealthy, returning errors or behaving unexpectedly. Use when the user says a site/app on the engine is down, broken, slow, erroring, or a deploy/pipeline failed.
---

# Debugging a site on Adhara Engine

Work from cheapest to most invasive. Don't change anything until you know the cause,
and tell the user before restarting, rolling back or redeploying production.

## 1. Gather state

- `get_site` (CLI: `site info T/W/S`, `site status T/W/S`, `deploy list T/W/S`,
  `pipeline list T/W/S`): container state, health status, current deployment version,
  recent deployments and pipeline runs.
- Latest pipeline failed? `get_pipeline` (CLI: `pipeline info ID`) — the failing stage
  and its log tail:
  - **clone**: bad git URL/branch or private repo without access.
  - **build**: Dockerfile/dependency error — read the log tail; fix source and redeploy.
    For image sites the build stage is the pull: "pull access denied / unauthorized" →
    missing or wrong registry login (`list_registry_logins`); "not found / manifest
    unknown" → wrong image name or tag.
  - **push**: registry problem (engine-side; report it).
  - **deploy**: container failed to start or never became healthy — go to step 2.
- `get_logs` (CLI: `site logs T/W/S -n 300`): crashes, stack traces, "address already in
  use", "listening on 127.0.0.1" (must bind 0.0.0.0 and `$PORT`).

## 2. Look inside the container (if it is running)

`exec_in_site` (CLI: `site exec T/W/S -- CMD`):
- `env` — is `PORT` and the expected config present? (contains secrets: don't echo
  values back to the user unnecessarily)
- `ps aux` or `ls /proc/*/cmdline` — is the process up?
- a request to `localhost:$PORT/health-path` — does it answer inside the container?
- `ls -la /app`, `df -h`, `cat` config files.

## 3. Common causes and fixes

| Symptom | Likely cause | Fix |
|---|---|---|
| Unhealthy, logs look fine | wrong port or health path | listen on `$PORT`; set `container_port` / `health_check_path` |
| Crash on start: missing variable | env not set | `set_env` then it restarts |
| Started failing after a deploy or env change | regression | `list_releases` shows what changed; `rollback_site`, then fix |
| Disk full on the engine host | old release images | `get_cleanup_policy`, then `cleanup_releases` (dry run first) or a tighter `set_cleanup_policy` |
| Deploy failed "health check", site still up | new version didn't start; old one restored | read the error / `get_logs`; fix port, health path or crash |
| Works after restart, fails later | memory/resource leak | check logs; report |
| Build fails on dependencies | missing/incompatible package | fix requirements/package.json |

## 4. Fix and verify

- Uploaded-source sites: `read_source` → edit → `push_source`/`deploy_app` (full file
  set). Git sites: the fix belongs in the repo, then `deploy_site`.
- Config-only: `set_env` (restarts) or `restart_site`.
- Urgent outage: `rollback_site` first (preview with `preview_only=True` if unsure), investigate after.
- Verify: pipeline `succeeded`, `get_site` shows running/healthy, and a request via
  `exec_in_site` succeeds. Summarise cause, fix and how to undo it.
