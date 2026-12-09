---
name: adhara-run-program
description: Run a short program or script once on Adhara Engine in an isolated, resource-limited container and get its output and exit code — data processing, checks, migrations, scraping, calculations, trying code in a clean environment. Use when the user asks to "run this on the engine", "execute this script", or a task needs code run somewhere other than the local machine.
---

# Running a program once (jobs)

A job builds or pulls an image, runs one command, captures stdout+stderr, and cleans
everything up. It does not serve traffic — for that, use `adhara-ship-app`.

## From files

MCP:
```json
run_program {"workspace": "acme/tools",
  "files": [{"path": "main.py", "content": "import sys\nprint(sum(map(int, sys.argv[1:])))"}],
  "runtime": "python", "command": ["python", "main.py", "1", "2", "3"]}
```
CLI:
```bash
adhara-engine run acme/tools -d ./script -r python -- python main.py 1 2 3
```
`runtime`: `python` (installs requirements.txt), `node` (npm install), `shell` (alpine
with bash, curl, jq). Or include a Dockerfile.

## From an existing image

```json
run_program {"workspace": "acme/tools", "image": "alpine:3.20", "command": "echo hi && uname -a"}
```
```bash
adhara-engine run acme/tools -i alpine:3.20 -- sh -c 'echo hi && uname -a'
```
A string command runs with `sh -c`; a list is exec'd directly. Private images use the
workspace's stored registry logins (`list_registry_logins`). An image already present on
the engine is used as-is (not re-pulled); use a new tag or digest to force a fresh pull.

## Limits and options

- `timeout_seconds` (default 300, max 1800) → status `timed_out` when exceeded.
- `memory_mb` (default 512), `cpus` (default 1.0); out-of-memory shows in `error`.
- `network: false` / `--no-network` for untrusted code: no network at all. With network
  on, jobs reach the internet but never the engine's internal services.
- `env` for configuration and secrets (not files).
- Logs are capped at the last 1 MB.

## Reading the result

`status` is `succeeded`, `failed`, `timed_out` or `cancelled`; `exit_code` is the
program's; `logs` holds its output. If `status` is `failed` with no `logs`, the build
failed — read `build_logs`. The CLI exits with the program's exit code.

Long jobs: start with `wait: false` (CLI `--detach`), then `get_job` with
`wait_seconds` (CLI `job wait ID`). Cancel with `cancel_job` / `job cancel ID`.
