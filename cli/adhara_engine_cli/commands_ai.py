"""Agent-friendly commands: ship code, run programs, roll back, exec, tokens, MCP.

Registered onto the main Typer app by `register()` (called from main.py), so
they share the global --api-url / --token / --json options.

Every command that starts a pipeline waits for it by default and exits
non-zero if it fails, so scripts and AI agents can chain commands safely.
"""

from __future__ import annotations

import base64
import sys
from pathlib import Path
from typing import Callable, List, Optional

import typer

from adhara_engine_cli import agent_ops, claude_integration, config
from adhara_engine_cli.client import EngineAPIError, EngineClient
from adhara_engine_cli.output import (
    console, err_console, is_json_mode, print_detail, print_error, print_json,
    print_success, print_table,
)
from adhara_engine_cli.packing import tar_directory
from adhara_engine_cli.resolve import resolve_tenant

RUNTIME_HELP = "Generate a Dockerfile if none is present: python | node | static | shell"
PASSTHROUGH = {"allow_extra_args": True, "ignore_unknown_options": True}

# Permission presets for `token create`.
TOKEN_PRESETS = {
    "viewer": ["workspace:view", "site:view", "site:logs"],
    "deployer": [
        "workspace:view", "site:view", "site:logs", "site:create", "site:update",
        "site:deploy", "site:restart", "site:stop", "site:rollback", "site:env",
    ],
    "runner": ["workspace:view", "workspace:run_jobs"],
    "agent": [
        "workspace:view", "workspace:run_jobs", "site:view", "site:logs", "site:create",
        "site:update", "site:deploy", "site:restart", "site:stop", "site:rollback",
        "site:env", "site:exec",
    ],
}


def print_claude_result(res: dict) -> None:
    console.print(f"[green]Installed skills[/green] {', '.join(res['skills'])} → {res['skills_dir']}")
    if res["mcp"] == "registered":
        console.print("[green]Registered MCP server 'adhara-engine' with Claude Code[/green]")
    elif res["mcp"] == "failed":
        err_console.print(f"[yellow]claude mcp add failed:[/yellow] {res['mcp_error']}")
        console.print("Run it yourself:  " + res["mcp_command"])
    elif res["mcp"] == "no-claude":
        console.print("Claude Code CLI not found. Register the MCP server later with:\n  "
                      + res["mcp_command"])


def register(app: typer.Typer, site_app: typer.Typer, pipeline_app: typer.Typer,
             registry_app: typer.Typer,
             get_client: Callable[[], EngineClient], handle: Callable) -> Callable:

    def progress(msg: str) -> None:
        # Progress goes to stderr so --json output on stdout stays parseable.
        err_console.print(f"[dim]{msg}[/dim]")

    def wait_and_report(run_id: str, path: str | None, timeout: int) -> dict:
        seen: dict[str, str] = {}

        def on_update(run):
            for st in run.get("stages") or []:
                if seen.get(st["name"]) != st["status"]:
                    seen[st["name"]] = st["status"]
                    if st["status"] not in ("pending",):
                        progress(f"  {st['name']}: {st['status']}")

        run = get_client().wait_pipeline(run_id, timeout=timeout, on_update=on_update)
        summary = agent_ops.summarize_pipeline(run)
        url = agent_ops.site_url(path, get_client()) if path else None
        if url:
            summary["url"] = url
        if is_json_mode():
            print_json(summary)
        elif summary["status"] == "succeeded":
            console.print(f"[green]Pipeline succeeded[/green] ({run_id})")
            if url:
                console.print(f"  [bold green]URL:[/bold green] {url}")
        else:
            console.print(f"[red]Pipeline {summary['status']}[/red] ({run_id})")
            for st in summary["stages"]:
                if st["status"] == "failed":
                    console.print(f"  [red]{st['name']} failed:[/red] {st.get('error')}")
                    if st.get("logs_tail"):
                        console.print(st["logs_tail"], markup=False, highlight=False)
        if summary["status"] != "succeeded":
            raise typer.Exit(1)
        return summary

    # ── login ────────────────────────────────────────────────────────────

    @app.command("login")
    def login(
        url: str = typer.Option(None, "--url", help="Engine API URL (default: current)"),
        token: str = typer.Option(None, "--token", help="API token (prompted if omitted)"),
        workspace: Optional[str] = typer.Option(
            None, "--workspace", "-w", help="Default workspace (tenant/workspace) for this profile"),
        profile_name: Optional[str] = typer.Option(
            None, "--profile-name", help="Save as this profile and make it current (default: active profile)"),
        claude: bool = typer.Option(
            False, "--claude", help="Also install the Claude Code skills and register the MCP server"),
    ):
        """Save the engine URL and token to ~/.config/adhara-engine/config.json.

        The web UI's setup page prints a ready-made `login --url ... --workspace ... --claude`.
        """
        def _run():
            base = url or get_client().base_url
            tok = token or typer.prompt("API token (empty for none)", default="",
                                        hide_input=True, show_default=False)
            probe = EngineClient(base, tok or None)
            probe.health()
            who = "reachable"
            if tok:
                try:
                    probe.list_tokens()  # needs only a valid credential, no scope
                    who = "authenticated"
                except EngineAPIError as e:
                    if e.status_code == 401:
                        print_error(f"Token rejected by {base}: {e.detail}")
            name = profile_name or config.active_profile_name()
            path = config.save_profile(name, base, tok or None, workspace=workspace,
                                       make_current=bool(profile_name))
            extra = f", default workspace {workspace}" if workspace else ""
            print_success(f"Engine {base} {who}; saved to {path} (profile '{name}'{extra})")
            if claude:
                print_claude_result(claude_integration.install(None, True, name))
        handle(_run)

    # ── site push / rollback / exec / source ─────────────────────────────

    @site_app.command("push")
    def site_push(
        path: str = typer.Argument(..., help="tenant/workspace/site or site UUID"),
        directory: Path = typer.Argument(Path("."), help="Directory to upload"),
        runtime: Optional[str] = typer.Option(None, "--runtime", "-r", help=RUNTIME_HELP),
        start: Optional[str] = typer.Option(None, "--start", "-s", help="Start command for generated Dockerfile"),
        deploy: bool = typer.Option(True, "--deploy/--no-deploy", help="Build and deploy after upload"),
        wait: bool = typer.Option(True, "--wait/--no-wait", help="Wait for the pipeline"),
        timeout: int = typer.Option(900, "--timeout", help="Seconds to wait"),
    ):
        """Upload a local directory as the site's source and deploy it (no git needed)."""
        def _run():
            c = get_client()
            site = agent_ops.site_ref(c, path)
            archive, count = tar_directory(directory)
            progress(f"Uploading {count} files ({len(archive) // 1024} KB) from {directory}...")
            res = c.push_source_archive(site["id"], archive, runtime=runtime,
                                        start_command=start, deploy=deploy)
            run_id = res.get("pipeline_run_id")
            if not (wait and run_id):
                print_detail(res, f"Source pushed — {path}")
                return
            progress(f"Upload {res['upload']['id']} stored; pipeline {run_id} started")
            wait_and_report(run_id, path if "/" in path else agent_ops.site_path(c, site), timeout)
        handle(_run)

    @site_app.command("releases")
    def site_releases(
        path: str = typer.Argument(..., help="tenant/workspace/site or site UUID"),
        limit: int = typer.Option(20, "--limit", "-n"),
    ):
        """List a site's versions (releases), newest first, and which can be rolled back to."""
        def _run():
            c = get_client()
            site = agent_ops.site_ref(c, path)
            rows = c.list_releases(site["id"], limit=limit)
            if is_json_mode():
                print_json(rows)
                return
            for r in rows:
                r["v"] = f"v{r['version']}" + (" ◀ live" if r["is_live"] else "")
                why = r.get("trigger") or ""
                if r.get("restored_from_version"):
                    why += f" of v{r['restored_from_version']}"
                r["why"] = why
                ch = r.get("env_changes") or {}
                r["env"] = ", ".join(
                    [f"+{k}" for k in ch.get("added", [])] + [f"-{k}" for k in ch.get("removed", [])]
                    + [f"~{k}" for k in ch.get("changed", [])]
                )
                r["when"] = (r.get("deployed_at") or r.get("created_at") or "")[:19].replace("T", " ")
                r["rollback"] = "yes" if r["can_rollback"] else ""
                r["note"] = (r.get("error") or "")[:60]
            print_table(
                [("v", "Version"), ("status", "Status"), ("why", "Trigger"), ("when", "When"),
                 ("image", "Image"), ("env", "Env changes"), ("rollback", "Can roll back"),
                 ("note", "Error")],
                rows, title=f"Releases — {path}",
            )
        handle(_run)

    @site_app.command("retention")
    def site_retention(
        path: str = typer.Argument(..., help="tenant/workspace/site or site UUID"),
        set_: Optional[list[str]] = typer.Option(None, "--set", help="Override a policy value, e.g. --set keep_last=5 (repeatable)"),
        inherit: bool = typer.Option(False, "--inherit", help="Drop this site's overrides and use the platform policy"),
    ):
        """Show (or change) a site's release cleanup policy and which releases it keeps."""
        def _run():
            c = get_client()
            site = agent_ops.site_ref(c, path)
            if inherit:
                res = c.set_site_retention(site["id"], None)
            elif set_:
                res = c.set_site_retention(site["id"], _parse_policy(set_), replace=False)
            else:
                res = c.get_site_retention(site["id"])
            if is_json_mode():
                print_json(res)
                return
            _print_policy(res, "site")
            rows = []
            for r in res["releases"]:
                verdict = "clean next run" if r["will_clean"] else ("keep" if r["keep"] else "")
                rows.append({"v": f"v{r['version']}", "verdict": verdict,
                             "why": ", ".join(r["reasons"]), "image": r.get("image") or ""})
            print_table([("v", "Version"), ("verdict", "Decision"), ("why", "Why"), ("image", "Image")],
                        rows, title=f"Releases — {path}")
            sm = res["summary"]
            err_console.print(f"{sm['kept']} kept, {sm['to_clean']} to clean up, "
                              f"{sm['cleaned']} already cleaned up, {sm['pinned']} pinned")
        handle(_run)

    @site_app.command("cleanup")
    def site_cleanup(
        path: str = typer.Argument(..., help="tenant/workspace/site or site UUID"),
        dry_run: bool = typer.Option(False, "--dry-run", help="Only show what would be cleaned up"),
        yes: bool = typer.Option(False, "--yes", "-y", help="Don't ask for confirmation"),
    ):
        """Clean up old releases now per the site's policy (deletes their images)."""
        def _run():
            c = get_client()
            site = agent_ops.site_ref(c, path)
            if not dry_run and not yes and sys.stdin.isatty() and not is_json_mode():
                preview = c.run_site_retention(site["id"], dry_run=True)
                if not preview["cleaned"]:
                    err_console.print("Nothing to clean up.")
                    return
                _print_report(preview)
                if not typer.confirm("Clean these up? They can no longer be rolled back to.", default=False):
                    raise typer.Exit(1)
            res = c.run_site_retention(site["id"], dry_run=dry_run)
            if is_json_mode():
                print_json(res)
            else:
                _print_report(res)
        handle(_run)

    @site_app.command("pin")
    def site_pin(
        path: str = typer.Argument(..., help="tenant/workspace/site or site UUID"),
        version: int = typer.Argument(..., help="Release version to pin"),
        unpin: bool = typer.Option(False, "--unpin", help="Remove the pin"),
    ):
        """Pin a release so cleanup never removes it (it can always be rolled back to)."""
        def _run():
            c = get_client()
            site = agent_ops.site_ref(c, path)
            res = c.pin_release(site["id"], version, pinned=not unpin)
            print_success(f"v{res['version']} {'pinned' if res['pinned'] else 'unpinned'}")
        handle(_run)

    @site_app.command("rollback")
    def site_rollback(
        path: str = typer.Argument(..., help="tenant/workspace/site or site UUID"),
        version: Optional[int] = typer.Option(None, "--version", "-v",
                                              help="Release to put back (default: the previous good one)"),
        keep_env: bool = typer.Option(False, "--keep-env",
                                      help="Keep today's env vars instead of restoring that release's"),
        yes: bool = typer.Option(False, "--yes", "-y", help="Don't ask for confirmation"),
        wait: bool = typer.Option(True, "--wait/--no-wait"),
        timeout: int = typer.Option(600, "--timeout"),
    ):
        """Put back an earlier release: its image (no rebuild) and the config it ran with."""
        def _run():
            c = get_client()
            site = agent_ops.site_ref(c, path)
            pv = c.rollback_preview(site["id"], version=version, restore_env=not keep_env)
            tgt, cur = pv["target"], pv.get("current") or {}
            err_console.print(f"Roll back {path}: v{cur.get('version', '?')} → v{tgt['version']} "
                              f"(deployed {(tgt.get('deployed_at') or '')[:16].replace('T', ' ')})")
            for key, ch in pv["changes"].items():
                if key == "env":
                    parts = [f"+{k}" for k in ch["added"]] + [f"-{k}" for k in ch["removed"]] \
                        + [f"~{k}" for k in ch["changed"]]
                    verb = "restored" if ch["restored"] else "NOT restored (--keep-env)"
                    err_console.print(f"  env vars {verb}: {', '.join(parts)}")
                else:
                    err_console.print(f"  {key}: {ch['from']} → {ch['to']}")
            for w in pv["warnings"]:
                err_console.print(f"  [yellow]![/yellow] {w}")
            if not yes and sys.stdin.isatty() and not is_json_mode():
                if not typer.confirm("Roll back?", default=True):
                    raise typer.Exit(1)
            res = c.rollback_site(site["id"], version=tgt["version"], restore_env=not keep_env)
            if not wait:
                print_detail(res, f"Rollback — {path}")
                return
            progress(f"Rolling back to v{res['target_version']} ({res['image']})")
            wait_and_report(res["pipeline_run_id"], path if "/" in path else None, timeout)
        handle(_run)

    @site_app.command("exec", context_settings=PASSTHROUGH)
    def site_exec(
        ctx: typer.Context,
        path: str = typer.Argument(..., help="tenant/workspace/site or site UUID"),
        timeout: int = typer.Option(30, "--timeout", help="Seconds (max 300)"),
        workdir: Optional[str] = typer.Option(None, "--workdir", "-w"),
        user: Optional[str] = typer.Option(None, "--user"),
    ):
        """Run a command in the live container:  site exec t/w/s -- ls -la /app"""
        def _run():
            argv = [a for a in ctx.args if a != "--"]
            if not argv:
                print_error("Give a command after --, e.g. site exec t/w/s -- env")
            c = get_client()
            site = agent_ops.site_ref(c, path)
            res = c.exec_in_site(site["id"], argv, timeout=timeout, workdir=workdir, user=user)
            if is_json_mode():
                print_json(res)
            else:
                sys.stdout.write(res.get("output") or "")
                sys.stdout.flush()
                if res.get("truncated"):
                    err_console.print("[yellow](output truncated)[/yellow]")
            raise typer.Exit(res.get("exit_code") or 0)
        handle(_run)

    @site_app.command("source")
    def site_source(
        path: str = typer.Argument(..., help="tenant/workspace/site or site UUID"),
        file: Optional[str] = typer.Option(None, "--file", "-f", help="Print one file"),
        upload: Optional[str] = typer.Option(None, "--upload", help="Upload ID (default: latest)"),
        out: Optional[Path] = typer.Option(None, "--out", "-o", help="Write the whole tree to this directory"),
        history: bool = typer.Option(False, "--history", help="List stored uploads instead"),
    ):
        """Read back the uploaded source of a site (to edit and push again)."""
        def _run():
            c = get_client()
            site = agent_ops.site_ref(c, path)
            if history:
                rows = c.list_source_uploads(site["id"])
                print_table([("id", "Upload"), ("digest", "Digest"), ("file_count", "Files"),
                             ("size_bytes", "Bytes"), ("created_at", "Created"),
                             ("created_by", "By")], rows, f"Uploads — {path}")
                return
            res = c.read_source(site["id"], upload_id=upload, path=file)
            files = res.get("files") or []
            if file:
                f = files[0] if files else None
                if not f or f.get("content") is None:
                    print_error(f"{file}: not found or too large to show")
                if is_json_mode():
                    print_json(f)
                elif f["encoding"] == "base64":
                    sys.stdout.buffer.write(base64.b64decode(f["content"]))
                else:
                    sys.stdout.write(f["content"])
                return
            if out:
                out.mkdir(parents=True, exist_ok=True)
                root = out.resolve()
                for f in files:
                    if f.get("content") is None:
                        err_console.print(f"[yellow]skipped (too large): {f['path']}[/yellow]")
                        continue
                    dest = (out / f["path"]).resolve()
                    if root not in dest.parents:
                        continue
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    data = (base64.b64decode(f["content"]) if f["encoding"] == "base64"
                            else f["content"].encode())
                    dest.write_bytes(data)
                print_success(f"Wrote {len(files)} files from upload {res['upload_id']} to {out}")
                return
            print_table([("path", "Path"), ("size", "Bytes"), ("encoding", "Encoding")],
                        [{k: v for k, v in f.items() if k != "content"} for f in files],
                        f"Source — {path} (upload {res['upload_id']})")
        handle(_run)

    # ── pipeline wait ────────────────────────────────────────────────────

    @pipeline_app.command("wait")
    def pipeline_wait(
        pipeline_id: str = typer.Argument(..., help="Pipeline run ID"),
        timeout: int = typer.Option(900, "--timeout"),
    ):
        """Wait for a pipeline to finish; exit 1 unless it succeeded."""
        handle(lambda: wait_and_report(pipeline_id, None, timeout))

    # ── app up ───────────────────────────────────────────────────────────

    app_app = typer.Typer(help="Create-or-update an app from a directory in one step.")
    app.add_typer(app_app, name="app")

    @app_app.command("up")
    def app_up(
        workspace: str = typer.Argument(..., help="tenant/workspace or workspace UUID"),
        slug: str = typer.Argument(..., help="App slug (lowercase, dashes)"),
        directory: Optional[Path] = typer.Argument(None, help="Directory with the program (default: .)"),
        image: Optional[str] = typer.Option(None, "--image", "-i",
                                            help="Deploy a registry image instead of a directory"),
        runtime: Optional[str] = typer.Option(None, "--runtime", "-r", help=RUNTIME_HELP),
        start: Optional[str] = typer.Option(None, "--start", "-s", help="Start command"),
        port: int = typer.Option(8080, "--port", "-p", help="Port the program listens on ($PORT)"),
        health: str = typer.Option("/", "--health", help="Health check path"),
        env: Optional[List[str]] = typer.Option(None, "--env", "-e", help="KEY=VALUE (repeatable)"),
        name: Optional[str] = typer.Option(None, "--name", help="Display name"),
        wait: bool = typer.Option(True, "--wait/--no-wait"),
        timeout: int = typer.Option(900, "--timeout"),
    ):
        """Deploy DIRECTORY (or --image) as WORKSPACE/SLUG, creating the site if needed.

        \b
        adhara-engine app up acme/tools hello ./hello -r python
        adhara-engine app up acme/tools grafana -i grafana/grafana:11.2.0 -p 3000 --health /api/health
        Private images need a login first: adhara-engine registry login HOST -w acme/tools
        """
        def _run():
            if image and directory:
                print_error("Give a directory or --image, not both")
            if image and (runtime or start):
                print_error("--runtime/--start apply to directories, not --image")
            c = get_client()
            ws = agent_ops.workspace_ref(c, workspace)
            files = None
            if image:
                progress(f"Deploying image {image} as {slug}...")
            else:
                files = agent_ops.files_from_dir(directory or Path("."))
                progress(f"Uploading {len(files)} files as {slug}...")
            res = c.upsert_app(ws["id"], slug, files, image=image, runtime=runtime, start_command=start,
                               container_port=port, health_check_path=health,
                               env=agent_ops.split_env(env) or None, name=name)
            verb = "Created" if res.get("created") else "Updated"
            progress(f"{verb} {slug} (site {res['site_id']})")
            if not (wait and res.get("pipeline_run_id")):
                print_detail(res, f"App {slug}")
                return
            tenant_slug = res["hostname"].split(".")[2] if res["hostname"].count(".") >= 3 else None
            path = f"{tenant_slug}/{ws['slug']}/{slug}" if tenant_slug else None
            wait_and_report(res["pipeline_run_id"], path, timeout)
            host_port = c.get_site(res["site_id"]).get("host_port")
            if host_port and not is_json_mode():
                console.print(f"  [bold green]Port:[/bold green] http://localhost:{host_port}")
        handle(_run)

    # ── registry logins ──────────────────────────────────────────────────

    def _cred_scope(c: EngineClient, workspace: str | None, tenant: str | None) -> dict:
        if bool(workspace) == bool(tenant):
            print_error("Give --workspace T/W (this workspace) or --tenant T (all its workspaces)")
        if workspace:
            return {"workspace_id": str(agent_ops.workspace_ref(c, workspace)["id"])}
        t = tenant if agent_ops._is_uuid(tenant) else resolve_tenant(c, tenant)["id"]
        return {"tenant_id": str(t)}

    @registry_app.command("login")
    def registry_login(
        registry: str = typer.Argument(..., help="Registry host: docker.io, ghcr.io, registry.example.com:5000"),
        username: str = typer.Option(..., "--username", "-u", help="GCP JSON key: _json_key; ECR: AWS"),
        password: Optional[str] = typer.Option(None, "--password", "-p",
                                               help="Password/token (prefer --password-stdin)"),
        password_stdin: bool = typer.Option(False, "--password-stdin", help="Read the password from stdin"),
        workspace: Optional[str] = typer.Option(None, "--workspace", "-w", help="tenant/workspace"),
        tenant: Optional[str] = typer.Option(None, "--tenant", help="Tenant slug (shared by all workspaces)"),
        verify: bool = typer.Option(True, "--verify/--no-verify", help="Test the login first"),
    ):
        """Store a registry login so the engine can pull private images."""
        def _run():
            secret = password
            if password_stdin:
                secret = sys.stdin.read().strip()
            if not secret:
                secret = typer.prompt("Password/token", hide_input=True)
            c = get_client()
            res = c.set_registry_credential(registry, username, secret, verify=verify,
                                            **_cred_scope(c, workspace, tenant))
            print_success(f"Stored {res['registry']} login for {res['username']} ({res['scope']} scope)")
        handle(_run)

    @registry_app.command("logins")
    def registry_logins(
        workspace: Optional[str] = typer.Option(None, "--workspace", "-w", help="tenant/workspace"),
        tenant: Optional[str] = typer.Option(None, "--tenant", help="Tenant slug"),
    ):
        """List stored registry logins (passwords are never shown)."""
        def _run():
            c = get_client()
            print_table([("registry", "Registry"), ("username", "Username"), ("scope", "Scope"),
                         ("updated_at", "Updated")],
                        c.list_registry_credentials(**_cred_scope(c, workspace, tenant)),
                        "Registry logins")
        handle(_run)

    @registry_app.command("logout")
    def registry_logout(
        registry: str = typer.Argument(...),
        workspace: Optional[str] = typer.Option(None, "--workspace", "-w"),
        tenant: Optional[str] = typer.Option(None, "--tenant"),
    ):
        """Remove a stored registry login."""
        def _run():
            c = get_client()
            c.delete_registry_credential(registry, **_cred_scope(c, workspace, tenant))
            print_success(f"Removed {registry} login")
        handle(_run)

    # ── run (one-off programs) ───────────────────────────────────────────

    @app.command("run", context_settings=PASSTHROUGH)
    def run_program(
        ctx: typer.Context,
        workspace: str = typer.Argument(..., help="tenant/workspace or workspace UUID"),
        directory: Optional[Path] = typer.Option(None, "--dir", "-d", help="Directory with the program"),
        image: Optional[str] = typer.Option(None, "--image", "-i", help="Run an existing image instead"),
        runtime: Optional[str] = typer.Option(None, "--runtime", "-r", help=RUNTIME_HELP),
        env: Optional[List[str]] = typer.Option(None, "--env", "-e", help="KEY=VALUE (repeatable)"),
        timeout: int = typer.Option(300, "--timeout", help="Kill after N seconds (max 1800)"),
        memory: int = typer.Option(512, "--memory", help="Memory limit in MB"),
        cpus: float = typer.Option(1.0, "--cpus"),
        network: bool = typer.Option(True, "--network/--no-network", help="Allow outbound network"),
        name: str = typer.Option("job", "--name"),
        detach: bool = typer.Option(False, "--detach", help="Return the job ID without waiting"),
    ):
        """Run a program once in an isolated container and print its output.

        \b
        adhara-engine run demo/tools -d ./script -r python -- python main.py --flag
        adhara-engine run demo/tools -i alpine:3.20 -- sh -c 'echo hi'
        Exits with the program's exit code.
        """
        def _run():
            if bool(directory) == bool(image):
                print_error("Give exactly one of --dir or --image")
            argv = [a for a in ctx.args if a != "--"] or None
            c = get_client()
            ws = agent_ops.workspace_ref(c, workspace)
            body = dict(name=name, image=image, runtime=runtime, command=argv,
                        env=agent_ops.split_env(env), timeout_seconds=timeout,
                        memory_mb=memory, cpus=cpus, network=network,
                        wait=0 if detach else 60)
            if directory:
                body["files"] = agent_ops.files_from_dir(directory)
            job = c.create_job(ws["id"], **body)
            if detach:
                print_detail({"id": job["id"], "status": job["status"]}, "Job started")
                return
            progress(f"Job {job['id']} {job['status']}...")
            if job["status"] not in ("succeeded", "failed", "timed_out", "cancelled"):
                job = c.wait_job(job["id"], timeout=timeout + 600)
            _print_job_result(job)
        handle(_run)

    def _print_job_result(job: dict) -> None:
        if is_json_mode():
            print_json(job)
        else:
            if job.get("status") != "succeeded" and job.get("build_logs") and not job.get("logs"):
                err_console.print("[yellow]Build logs:[/yellow]")
                sys.stderr.write(job["build_logs"][-8000:] + "\n")
            sys.stdout.write(job.get("logs") or "")
            sys.stdout.flush()
            colour = "green" if job["status"] == "succeeded" else "red"
            err_console.print(f"[{colour}]job {job['status']}[/{colour}] exit={job.get('exit_code')}"
                              + (f" — {job['error']}" if job.get("error") else ""))
        code = job.get("exit_code")
        raise typer.Exit(code if isinstance(code, int) and code != 0
                         else (0 if job["status"] == "succeeded" else 1))

    retention_app = typer.Typer(help="Platform-wide release cleanup policy (old release images).")
    app.add_typer(retention_app, name="retention")

    @retention_app.command("policy")
    def retention_policy(
        set_: Optional[list[str]] = typer.Option(None, "--set", help="Change a value, e.g. --set keep_last=15 (repeatable)"),
        reset: bool = typer.Option(False, "--reset", help="Go back to the built-in defaults"),
    ):
        """Show or change the platform's default cleanup policy (sites can override it)."""
        def _run():
            c = get_client()
            if reset:
                res = c.set_platform_retention({}, replace=True)
            elif set_:
                res = c.set_platform_retention(_parse_policy(set_))
            else:
                res = c.get_platform_retention()
            if is_json_mode():
                print_json(res)
            else:
                _print_policy(res, "platform")
        handle(_run)

    @retention_app.command("run")
    def retention_run(
        dry_run: bool = typer.Option(False, "--dry-run", help="Only show what would be cleaned up"),
        yes: bool = typer.Option(False, "--yes", "-y", help="Don't ask for confirmation"),
    ):
        """Clean up old releases on every site now."""
        def _run():
            c = get_client()
            if not dry_run and not yes and sys.stdin.isatty() and not is_json_mode():
                pv = c.run_platform_retention(dry_run=True)
                for r in pv["sites"]:
                    _print_report(r)
                if not pv["releases_cleaned"]:
                    err_console.print("Nothing to clean up.")
                    return
                if not typer.confirm(f"Clean up {pv['releases_cleaned']} release(s)?", default=False):
                    raise typer.Exit(1)
            res = c.run_platform_retention(dry_run=dry_run)
            if is_json_mode():
                print_json(res)
                return
            for r in res["sites"]:
                _print_report(r)
            verb = "Would clean" if dry_run else "Cleaned"
            err_console.print(f"{verb} {res['releases_cleaned']} release(s) on {res['sites_checked']} site(s); "
                              f"up to {_fmt_bytes(res['bytes_freed'])}"
                              + (f"; registry GC: {res['registry_gc']}" if res.get("registry_gc") else ""))
        handle(_run)

    job_app = typer.Typer(help="Inspect and cancel one-off program runs.")
    app.add_typer(job_app, name="job")

    @job_app.command("list")
    def job_list(
        workspace: str = typer.Argument(..., help="tenant/workspace or workspace UUID"),
        limit: int = typer.Option(20, "--limit"),
    ):
        """List recent jobs in a workspace."""
        def _run():
            c = get_client()
            ws = agent_ops.workspace_ref(c, workspace)
            print_table([("id", "ID"), ("name", "Name"), ("status", "Status"),
                         ("exit_code", "Exit"), ("created_at", "Created")],
                        c.list_jobs(ws["id"], limit=limit), f"Jobs — {workspace}")
        handle(_run)

    @job_app.command("info")
    def job_info(job_id: str = typer.Argument(...)):
        """Show a job (including logs)."""
        handle(lambda: print_detail(get_client().get_job(job_id), f"Job {job_id}"))

    @job_app.command("wait")
    def job_wait(job_id: str = typer.Argument(...), timeout: int = typer.Option(1800, "--timeout")):
        """Wait for a job and print its output; exits with its exit code."""
        handle(lambda: _print_job_result(get_client().wait_job(job_id, timeout=timeout)))

    @job_app.command("cancel")
    def job_cancel(job_id: str = typer.Argument(...)):
        """Cancel a pending or running job."""
        handle(lambda: print_detail(get_client().cancel_job(job_id), f"Job {job_id}"))

    # ── tokens ───────────────────────────────────────────────────────────

    token_app = typer.Typer(help="Create scoped API tokens (e.g. for an AI agent).")
    app.add_typer(token_app, name="token")

    @token_app.command("list")
    def token_list():
        """List your API tokens."""
        handle(lambda: print_table(
            [("id", "ID"), ("name", "Name"), ("token_prefix", "Prefix"),
             ("expires_at", "Expires"), ("last_used_at", "Last used"), ("revoked", "Revoked")],
            get_client().list_tokens(), "API tokens"))

    @token_app.command("create")
    def token_create(
        name: str = typer.Argument(..., help="Token name, e.g. 'claude-agent'"),
        workspace: Optional[List[str]] = typer.Option(None, "--workspace", "-w",
                                                      help="Scope to tenant/workspace (repeatable)"),
        site: Optional[List[str]] = typer.Option(None, "--site", "-s",
                                                 help="Scope to tenant/workspace/site (repeatable)"),
        preset: str = typer.Option("agent", "--preset", "-p",
                                   help="viewer | deployer | runner | agent"),
        perm: Optional[List[str]] = typer.Option(None, "--perm", help="Extra permission (repeatable)"),
        expires: Optional[str] = typer.Option(None, "--expires", help="ISO timestamp"),
        save: bool = typer.Option(False, "--save", help="Also save it as this CLI's token"),
    ):
        """Create a token limited to specific workspaces/sites. Printed once."""
        def _run():
            if preset not in TOKEN_PRESETS:
                print_error(f"Unknown preset '{preset}'. Choose: {', '.join(TOKEN_PRESETS)}")
            if not workspace and not site:
                print_error("Give at least one --workspace or --site to scope the token to")
            perms = sorted(set(TOKEN_PRESETS[preset]) | set(perm or []))
            c = get_client()
            scopes: list[dict] = []
            for ref in workspace or []:
                ws = agent_ops.workspace_ref(c, ref)
                scopes.append({"resource_type": "workspace", "resource_id": str(ws["id"]),
                               "permissions": perms})
            for ref in site or []:
                s = agent_ops.site_ref(c, ref)
                scopes.append({"resource_type": "site", "resource_id": str(s["id"]),
                               "permissions": [p for p in perms if p.startswith("site:")]})
            res = c.create_token(name, scopes, expires)
            if save:
                config.save(c.base_url, res["token"])
            if is_json_mode():
                print_json(res)
            else:
                console.print(f"\n[bold]Token '{name}' created[/bold] (shown once):\n")
                console.print(f"  {res['token']}\n", markup=False)
                console.print(f"  Permissions: {', '.join(perms)}")
                if save:
                    console.print(f"  Saved to {config.config_path()}")
                console.print()
        handle(_run)

    @token_app.command("revoke")
    def token_revoke(token_id: str = typer.Argument(...)):
        """Revoke a token immediately."""
        def _run():
            get_client().revoke_token(token_id)
            print_success(f"Token {token_id} revoked")
        handle(_run)

    # ── MCP + Claude integration ─────────────────────────────────────────

    @app.command("mcp")
    def mcp_serve(
        http: bool = typer.Option(False, "--http", help="Serve streamable HTTP instead of stdio"),
        host: str = typer.Option("127.0.0.1", "--host"),
        port: int = typer.Option(8765, "--port"),
        read_only: bool = typer.Option(False, "--read-only", help="Only expose tools that change nothing"),
    ):
        """Run the Adhara Engine MCP server (for Claude Code, Claude Desktop, any MCP client)."""
        from adhara_engine_cli.mcp_server import build_server

        c = get_client()
        server = build_server(c.base_url, c.token, read_only=read_only)
        if http:
            server.run("streamable-http", host=host, port=port)
        else:
            server.run("stdio")

    claude_app = typer.Typer(help="Set up Claude Code to drive this engine.")
    app.add_typer(claude_app, name="claude")

    @claude_app.command("install")
    def claude_install(
        project: Optional[Path] = typer.Option(
            None, "--project", help="Install into PROJECT/.claude/skills (default: ~/.claude/skills)"),
        register_mcp: bool = typer.Option(True, "--mcp/--no-mcp", help="Register the MCP server with `claude mcp add`"),
        profile: Optional[str] = typer.Option(None, "--profile",
                                              help="Pin the MCP server to this saved profile"),
    ):
        """Install the Adhara Engine skills for Claude Code and register the MCP server."""
        res = claude_integration.install(project, register_mcp, profile)
        print_claude_result(res)
        url, tok = config.resolve()
        if not tok:
            console.print("[yellow]No token saved yet.[/yellow] Run `adhara-engine setup` "
                          "(or `adhara-engine login`).")
        else:
            console.print(f"MCP server will use {url} (profile '{profile or config.active_profile_name()}').")

    return wait_and_report


def _parse_policy(pairs: list[str]) -> dict:
    """['keep_last=5', 'enabled=false'] -> {'keep_last': 5, 'enabled': False}"""
    out: dict = {}
    for pair in pairs:
        key, sep, value = pair.partition("=")
        if not sep:
            raise typer.BadParameter(f"Expected key=value, got '{pair}'")
        key, value = key.strip(), value.strip().lower()
        if value in ("true", "yes", "on"):
            out[key] = True
        elif value in ("false", "no", "off"):
            out[key] = False
        else:
            try:
                out[key] = int(value)
            except ValueError:
                raise typer.BadParameter(f"{key}: expected a number or true/false, got '{value}'")
    return out


def _fmt_bytes(n: int | None) -> str:
    n = float(n or 0)
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1000:
            return f"{n:.0f} {unit}"
        n /= 1000
    return f"{n:.1f} TB"


def _print_policy(res: dict, scope: str) -> None:
    p, src = res["policy"], res.get("sources") or {}
    labels = {
        "enabled": "Cleanup on", "keep_last": "Keep the last N releases",
        "keep_within_days": "Keep everything from the last N days", "keep_daily": "One per day for N days",
        "keep_weekly": "One per week for N weeks", "keep_monthly": "One per month for N months",
        "max_age_days": "Never keep by date beyond N days",
    }
    rows = [{"key": k, "what": labels.get(k, k), "value": str(v), "from": src.get(k, "")} for k, v in p.items()]
    print_table([("key", "Setting"), ("what", "Meaning"), ("value", "Value"), ("from", "From")],
                rows, title=f"Release cleanup policy ({scope})")


def _print_report(r: dict) -> None:
    verb = "would clean" if r.get("dry_run") else "cleaned"
    if not r.get("cleaned"):
        err_console.print(f"{r.get('site', '')}: nothing to clean up")
    for c in r.get("cleaned", []):
        detail = c.get("note") or (_fmt_bytes(c.get("bytes")) if c.get("removed") else "")
        err_console.print(f"{r.get('site', '')} v{c['version']}: {verb} ({', '.join(c['reasons'])})"
                          + (f" — {detail}" if detail else ""))
    for e in r.get("errors", []):
        err_console.print(f"[red]{r.get('site', '')}: {e}[/red]")
