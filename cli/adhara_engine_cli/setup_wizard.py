"""`adhara-engine setup` — connect to an engine and get an account ready for people and AI.

Steps (each skippable, every prompt has a flag so AI tools can run it
non-interactively with --yes):

  1. Connect      engine URL, health, engine info
  2. Admin access find an admin token: --admin-token / $ADHARA_ADMIN_TOKEN /
                  the repo's .env (local) / over SSH from the server's .env
                  (creating it with `make token` if needed) / prompt
  3. Tenant       pick or create
  4. Workspace    pick or create
  5. AI token     scoped token for the workspace, saved as the current profile
                  (the admin token is saved as profile "admin" unless --no-save-admin)
  6. Domains      check the site hostname domain and wildcard DNS; explain custom domains
  7. Registry     optional private registry login
  8. Claude       install skills + register the MCP server; print MCP JSON for other tools
  9. Smoke test   deploy a tiny app, check it answers, remove it

Also registers `whoami` and `profile list|use|remove`.
"""

from __future__ import annotations

import os
import re
import shlex
import socket
import subprocess
import sys
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import urlparse

import httpx
import typer

from adhara_engine_cli import agent_ops, claude_integration, config
from adhara_engine_cli.client import EngineAPIError, EngineClient
from adhara_engine_cli.output import console, err_console, is_json_mode, print_json, print_table

HELLO_APP = '''import os, http.server

class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.end_headers()
        self.wfile.write(b"adhara-setup-ok\\n")

    def log_message(self, *args):
        pass

http.server.HTTPServer(("", int(os.environ["PORT"])), Handler).serve_forever()
'''
SMOKE_SLUG = "adhara-setup-check"


class SetupError(Exception):
    pass


def _slugify(value: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return s[:63].strip("-") or "default"


def _normalize_url(url: str) -> str:
    url = url.strip().rstrip("/")
    if not re.match(r"^https?://", url):
        url = "http://" + url
    if url.endswith("/api"):
        url = url[:-4]
    return url


def _is_local(host: str | None) -> bool:
    return host in ("localhost", "127.0.0.1", "::1") or (host or "").endswith(".localhost")


def _repo_root() -> Path | None:
    """The engine checkout this CLI was installed from (editable install), or cwd."""
    for cand in (Path.cwd(), Path(__file__).resolve().parents[2]):
        if (cand / "docker-compose.yml").is_file() and (cand / "Makefile").is_file():
            return cand
    return None


def _token_from_env_file(path: Path) -> str | None:
    try:
        for line in path.read_text().splitlines():
            if line.startswith("ADHARA_ENGINE_TOKEN="):
                return line.split("=", 1)[1].strip().strip('"').strip("'") or None
    except OSError:
        return None
    return None


def _token_via_ssh(target: str, key: str | None, remote_dir: str, create: bool) -> str | None:
    """Read (or create with `make token`) the admin token from the server's .env."""
    if remote_dir.startswith("~/"):
        cd = "cd ~/" + shlex.quote(remote_dir[2:])
    else:
        cd = "cd " + shlex.quote(remote_dir)
    grep = "grep -m1 '^ADHARA_ENGINE_TOKEN=' .env"
    remote = f"{cd} && ({grep}" + (f" || (make token >/dev/null 2>&1 && {grep})" if create else "") + ")"
    cmd = ["ssh", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=accept-new"]
    if key:
        cmd += ["-i", os.path.expanduser(key)]
    cmd += [target, remote]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise SetupError(f"SSH to {target} failed: {e}")
    if r.returncode != 0:
        raise SetupError(f"Could not read the admin token over SSH ({target}): "
                         f"{(r.stderr or r.stdout).strip()[-300:]}")
    line = r.stdout.strip().splitlines()[-1] if r.stdout.strip() else ""
    return line.split("=", 1)[1].strip() if "=" in line else None


class Wizard:
    def __init__(self, interactive: bool):
        self.interactive = interactive
        self.summary: dict = {}
        self.n = 0

    # ── output / prompts ────────────────────────────────────────────────
    def step(self, title: str) -> None:
        self.n += 1
        err_console.print(f"\n[bold cyan]{self.n}. {title}[/bold cyan]")

    def info(self, msg: str) -> None:
        err_console.print(f"   {msg}")

    def ok(self, msg: str) -> None:
        err_console.print(f"   [green]✓[/green] {msg}")

    def warn(self, msg: str) -> None:
        err_console.print(f"   [yellow]![/yellow] {msg}")

    def ask(self, prompt: str, default: str | None = None, *, required: bool = True,
            secret: bool = False, flag: str = "") -> str | None:
        if not self.interactive:
            if default is None and required:
                raise SetupError(f"{prompt}: no value (pass {flag} or run interactively)")
            return default
        value = typer.prompt(f"   {prompt}", default=default if default is not None else ("" if not required else None),
                             hide_input=secret, show_default=not secret and default not in (None, ""),
                             err=True)
        value = (value or "").strip()
        if required and not value:
            raise SetupError(f"{prompt} is required")
        return value or None

    def confirm(self, prompt: str, default: bool) -> bool:
        if not self.interactive:
            return default
        return typer.confirm(f"   {prompt}", default=default, err=True)


def run_setup(opts: dict) -> dict:
    w = Wizard(opts["interactive"])
    s = w.summary

    # ── 1. Connect ──────────────────────────────────────────────────────
    w.step("Connect to the engine")
    saved_url = config.get_profile().get("url")
    url = opts["url"] or os.environ.get("ADHARA_ENGINE_URL")
    if not url:
        url = w.ask("Engine URL (e.g. https://engine.example.com or http://203.0.113.7)",
                    saved_url or config.DEFAULT_URL, flag="--url")
    url = _normalize_url(url)
    probe = EngineClient(url, None)
    try:
        probe.health()
    except (httpx.HTTPError, EngineAPIError) as e:
        raise SetupError(f"Can't reach {url}/health ({e}). Is the engine running and the URL right? "
                         "On a server use http://SERVER_IP or https://YOUR_DOMAIN.")
    info = probe.engine_info()
    w.ok(f"{url} is up" + (f" (engine {info.get('version')})" if info.get("version") else ""))
    if not info:
        w.warn("This engine predates `adhara-engine setup` (no /api/v1/engine/info); update it "
               "for site URLs, domains and AI features.")
    s.update(url=url, engine=info)
    host = urlparse(url).hostname

    # ── 2. Admin access ─────────────────────────────────────────────────
    w.step("Admin access")
    admin_token = opts["admin_token"] or os.environ.get("ADHARA_ADMIN_TOKEN")
    source = "flag/env" if admin_token else None
    if not admin_token and opts["admin_token_file"]:
        admin_token = _token_from_env_file(Path(opts["admin_token_file"]).expanduser())
        source = opts["admin_token_file"] if admin_token else None
    if not admin_token and opts["ssh"]:
        w.info(f"Reading the admin token from {opts['ssh']}:{opts['remote_dir']}/.env ...")
        admin_token = _token_via_ssh(opts["ssh"], opts["ssh_key"], opts["remote_dir"], create=True)
        source = f"ssh {opts['ssh']}" if admin_token else None
    if not admin_token and config.load()["profiles"].get("admin", {}).get("url") == url:
        admin_token = config.get_profile("admin").get("token")
        source = "saved profile 'admin'" if admin_token else None
    repo = _repo_root()
    if not admin_token and _is_local(host) and repo:
        admin_token = _token_from_env_file(repo / ".env")
        source = f"{repo}/.env" if admin_token else None
        if not admin_token and w.confirm(f"No admin token in {repo}/.env — create one with `make token`?", True):
            r = subprocess.run(["make", "token"], cwd=repo, capture_output=True, text=True)
            if r.returncode != 0:
                w.warn(f"`make token` failed: {(r.stderr or r.stdout).strip()[-300:]}")
            admin_token = _token_from_env_file(repo / ".env")
            source = "make token" if admin_token else None
    if not admin_token:
        if not w.interactive:
            raise SetupError("No admin token. Pass --admin-token, --ssh USER@HOST (reads it from the "
                             "server), or run `make token` on the engine host.")
        w.info("Paste the admin API token (printed by the deploy script / `make token`, "
               "also ADHARA_ENGINE_TOKEN in the engine's .env).")
        admin_token = w.ask("Admin token", secret=True)
        source = "prompt"
    admin = EngineClient(url, admin_token)
    try:
        me = admin.whoami() if info else {}
        tenants = admin.list_tenants()
    except EngineAPIError as e:
        if e.status_code == 401:
            raise SetupError(f"The admin token was rejected: {e.detail}")
        if e.status_code == 403:
            raise SetupError("That token can't list tenants. Use the platform admin token "
                             "(`make token` on the engine host).")
        raise
    w.ok(f"Admin token accepted (from {source})" +
         (f" — {me.get('token_name') or me.get('sub')}" if me else ""))
    if opts["save_admin"]:
        config.save_profile("admin", url, admin_token)
        w.ok("Saved as profile 'admin' (use with: adhara-engine -P admin ...)")

    # ── 3. Tenant ───────────────────────────────────────────────────────
    w.step("Tenant (organization)")
    tenant_in = opts["tenant"]
    if not tenant_in:
        if tenants:
            w.info("Existing: " + ", ".join(t["slug"] for t in tenants))
        tenant_in = w.ask("Tenant — an existing slug, or a name to create",
                          tenants[0]["slug"] if tenants else None, flag="--tenant")
    tenant = next((t for t in tenants if tenant_in in (t["slug"], t["name"])
                   or _slugify(tenant_in) == t["slug"]), None)
    if tenant:
        w.ok(f"Using tenant '{tenant['slug']}'")
    else:
        email = opts["email"] or w.ask("Owner email for the new tenant", flag="--email")
        tenant = admin.create_tenant(tenant_in, email, slug=_slugify(tenant_in))
        w.ok(f"Created tenant '{tenant['slug']}'")
    s["tenant"] = tenant["slug"]

    # ── 4. Workspace ────────────────────────────────────────────────────
    w.step("Workspace")
    workspaces = admin.list_workspaces(tenant["id"])
    ws_in = opts["workspace"]
    if not ws_in:
        if workspaces:
            w.info("Existing: " + ", ".join(x["slug"] for x in workspaces))
        ws_in = w.ask("Workspace — an existing slug, or a name to create",
                      workspaces[0]["slug"] if workspaces else "apps", flag="--workspace")
    workspace = next((x for x in workspaces if ws_in in (x["slug"], x["name"])
                      or _slugify(ws_in) == x["slug"]), None)
    if workspace:
        w.ok(f"Using workspace '{workspace['slug']}'")
    else:
        workspace = admin.create_workspace(tenant["id"], ws_in, slug=_slugify(ws_in))
        w.ok(f"Created workspace '{workspace['slug']}'")
    ws_path = f"{tenant['slug']}/{workspace['slug']}"
    s["workspace"] = ws_path

    # ── 5. AI / CLI token ───────────────────────────────────────────────
    w.step("Token for the CLI and AI tools")
    from adhara_engine_cli.commands_ai import TOKEN_PRESETS

    profile = opts["profile"]
    perms = set(TOKEN_PRESETS[opts["preset"]])
    if opts["allow_registry_logins"]:
        perms.add("workspace:update")
    existing = config.get_profile(profile)
    token = None
    if (not opts["new_token"] and existing.get("url") == url and existing.get("token")
            and existing.get("workspace") == ws_path):
        try:
            mine = EngineClient(url, existing["token"]).whoami()
            covered = any(isinstance(sc, dict) and sc.get("resource_id") == str(workspace["id"])
                          and perms <= set(sc.get("permissions") or []) for sc in mine.get("scopes") or [])
            if covered:
                token = existing["token"]
                w.ok(f"Reusing the token saved in profile '{profile}' ({mine.get('token_name')})")
        except EngineAPIError:
            pass
    if not token:
        name = opts["token_name"] or f"ai-agent-{socket.gethostname()}"[:60]
        expires = None
        if opts["token_days"]:
            from datetime import datetime, timedelta, timezone
            expires = (datetime.now(timezone.utc) + timedelta(days=opts["token_days"])).isoformat()
        created = admin.create_token(name, [{
            "resource_type": "workspace", "resource_id": str(workspace["id"]),
            "permissions": sorted(perms),
        }], expires)
        token = created["token"]
        w.ok(f"Created token '{name}' ({opts['preset']} preset"
             + (", can store registry logins" if opts["allow_registry_logins"] else "")
             + (f", expires in {opts['token_days']} days" if opts["token_days"] else "") + ")")
    path = config.save_profile(profile, url, token, workspace=ws_path, make_current=True)
    w.ok(f"Saved as profile '{profile}' (current) in {path}")
    agent = EngineClient(url, token)
    agent_ops.workspace_ref(agent, ws_path)  # proves the scoped token can resolve its workspace
    s.update(profile=profile, token_prefix=token[:16], permissions=sorted(perms))

    # ── 6. Domains ──────────────────────────────────────────────────────
    w.step("Site URLs and domains")
    domain = info.get("platform_domain") or "localhost"
    public_ip = info.get("public_ip")
    s["platform_domain"] = domain
    if domain == "localhost":
        if _is_local(host):
            w.ok("Sites are served at http://SITE.WORKSPACE.TENANT.localhost on this machine")
        else:
            w.warn("The engine names sites *.localhost, which only resolves on the server itself.")
            w.info("To reach sites by name, on the server set in ~/projects/adhara_engine/.env:")
            ip_hint = public_ip or (host if re.fullmatch(r"[\d.]+", host or "") else "SERVER_IP")
            w.info(f"  PLATFORM_DOMAIN={ip_hint}.sslip.io      (zero-config wildcard DNS)")
            w.info("  or PLATFORM_DOMAIN=apps.example.com with DNS:  *.apps.example.com  A  SERVER_IP")
            w.info(f"  ENGINE_PUBLIC_IP={ip_hint}   SITES_HTTPS=true (with a real domain + ACME_EMAIL)")
            w.info("then: docker compose up -d api worker   (new deploys use the new names)")
            s["domain_action"] = "set PLATFORM_DOMAIN on the server"
    else:
        probe_name = f"check.{workspace['slug']}.{tenant['slug']}.{domain}"
        try:
            got = {r[4][0] for r in socket.getaddrinfo(probe_name, None)}
        except (socket.gaierror, UnicodeError):
            got = set()
        expect = public_ip
        if not expect and host and not _is_local(host):
            try:
                expect = socket.gethostbyname(host)
            except OSError:
                expect = None
        if got and (not expect or expect in got):
            w.ok(f"Wildcard DNS works: *.{domain} → {', '.join(sorted(got))}")
        elif got:
            w.warn(f"*.{domain} resolves to {', '.join(sorted(got))}, expected {expect}")
        else:
            w.warn(f"{probe_name} doesn't resolve. Add DNS:  *.{domain}  A  {expect or 'SERVER_IP'}")
            s["domain_action"] = f"add wildcard DNS *.{domain}"
        scheme = "https" if info.get("sites_https") else "http"
        w.info(f"Sites: {scheme}://SITE.{workspace['slug']}.{tenant['slug']}.{domain}")
    w.info("Custom domain for a site:  adhara-engine domain add "
           f"{ws_path}/SITE app.example.com   (then DNS: A → {public_ip or 'SERVER_IP'}; "
           "HTTPS is automatic)")

    # ── 7. Registry login (optional) ────────────────────────────────────
    reg = opts["registry"]
    if not reg and w.interactive and w.confirm("Add a private container registry login now?", False):
        reg = w.ask("Registry host (docker.io, ghcr.io, ...)")
    if reg:
        w.step("Private registry login")
        user = opts["registry_user"] or w.ask(f"{reg} username", flag="--registry-user")
        pw = os.environ.get("ADHARA_REGISTRY_PASSWORD") or w.ask(
            f"{reg} password / token", secret=True, flag="$ADHARA_REGISTRY_PASSWORD")
        res = admin.set_registry_credential(reg, user, pw, workspace_id=str(workspace["id"]))
        w.ok(f"Stored {res['registry']} login for {res['username']} on {ws_path}")
        s["registry"] = res["registry"]

    # ── 8. Claude / MCP ─────────────────────────────────────────────────
    w.step("AI tools (Claude Code skills + MCP server)")
    want_claude = opts["claude"]
    if want_claude is None:
        want_claude = w.confirm("Install the Claude Code skills and register the MCP server?", True)
    if want_claude:
        res = claude_integration.install(None, True, profile)
        w.ok(f"Skills installed: {', '.join(res['skills'])} → {res['skills_dir']}")
        if res["mcp"] == "registered":
            w.ok("MCP server 'adhara-engine' registered with Claude Code")
        elif res["mcp"] == "no-claude":
            w.info("Claude Code CLI not found; register later with: " + res["mcp_command"])
        else:
            w.warn(f"claude mcp add failed ({res['mcp_error']}); run: {res['mcp_command']}")
        s["claude"] = res["mcp"]
    w.info("Other MCP clients (Claude Desktop, Cursor, ...): add this server config:")
    import json as _json
    w.info(_json.dumps(claude_integration.mcp_json(profile)))

    # ── 9. Smoke test ───────────────────────────────────────────────────
    want_smoke = opts["smoke_test"]
    if want_smoke is None:
        want_smoke = w.confirm("Deploy a tiny test app to check everything works?", True)
    if want_smoke:
        w.step("Smoke test")
        s["smoke_test"] = _smoke_test(w, agent, admin, url, ws_path, workspace, opts["keep_test_app"])

    return s


def _smoke_test(w: Wizard, agent: EngineClient, admin: EngineClient, url: str, ws_path: str,
                workspace: dict, keep: bool) -> dict:
    res = agent.upsert_app(str(workspace["id"]), SMOKE_SLUG,
                           [{"path": "main.py", "content": HELLO_APP}],
                           runtime="python", container_port=8080)
    w.info(f"Deploying {ws_path}/{SMOKE_SLUG} ...")
    run = agent.wait_pipeline(res["pipeline_run_id"], timeout=600)
    out = {"pipeline": run.get("status")}
    if run.get("status") != "succeeded":
        summary = agent_ops.summarize_pipeline(run)
        failed = next((st for st in summary["stages"] if st["status"] == "failed"), {})
        w.warn(f"Pipeline {run.get('status')}: {failed.get('name')} — {failed.get('error')}")
        out["error"] = failed.get("error")
        return out
    w.ok("Build and deploy succeeded")
    site = agent.get_site(res["site_id"])
    hostname = res["hostname"]
    checks = [
        (res.get("url") or f"http://{hostname}", {}),                 # real DNS
        (url + "/", {"Host": hostname}),                              # via the engine's Traefik
    ]
    host = urlparse(url).hostname
    if site.get("host_port") and host:
        checks.append((f"http://{host}:{site['host_port']}/", {}))    # direct port
    reached = None
    for target, headers in checks:
        try:
            r = httpx.get(target, headers=headers, timeout=5, follow_redirects=True)
            if "adhara-setup-ok" in r.text:
                reached = target + (f" (Host: {headers['Host']})" if headers else "")
                break
        except httpx.HTTPError:
            continue
    if reached:
        w.ok(f"App answered at {reached}")
    else:
        w.warn("Deployed, but not reachable from here (DNS/firewall). It runs on the server; "
               f"check with: adhara-engine site exec {ws_path}/{SMOKE_SLUG} -- env")
    out.update(reached=reached, url=res.get("url"))
    if keep:
        w.info(f"Kept {ws_path}/{SMOKE_SLUG}")
    else:
        try:
            admin.delete_site(res["site_id"])
            w.ok("Removed the test app")
        except EngineAPIError as e:
            w.warn(f"Could not remove the test app: {e.detail}")
    return out


def register_setup(app: typer.Typer, get_client: Callable[[], EngineClient], handle: Callable) -> None:

    @app.command("setup")
    def setup(
        url: Optional[str] = typer.Option(None, "--url", help="Engine URL, e.g. https://engine.example.com"),
        admin_token: Optional[str] = typer.Option(None, "--admin-token",
                                                  help="Platform admin token (or $ADHARA_ADMIN_TOKEN)"),
        admin_token_file: Optional[str] = typer.Option(None, "--admin-token-file",
                                                       help="Read ADHARA_ENGINE_TOKEN from this .env"),
        ssh: Optional[str] = typer.Option(None, "--ssh", help="USER@HOST of the engine server: read "
                                          "(or create) the admin token there over SSH"),
        ssh_key: Optional[str] = typer.Option(None, "--ssh-key", help="SSH private key for --ssh"),
        remote_dir: str = typer.Option("~/projects/adhara_engine", "--remote-dir",
                                       help="Engine checkout on the server (for --ssh)"),
        tenant: Optional[str] = typer.Option(None, "--tenant", help="Tenant slug or name (created if new)"),
        email: Optional[str] = typer.Option(None, "--email", help="Owner email for a new tenant"),
        workspace: Optional[str] = typer.Option(None, "--workspace", help="Workspace slug or name (created if new)"),
        profile: str = typer.Option(config.DEFAULT_PROFILE, "--profile-name",
                                    help="Profile to save the scoped token in"),
        preset: str = typer.Option("agent", "--preset", help="Token permissions: viewer | deployer | runner | agent"),
        allow_registry_logins: bool = typer.Option(False, "--allow-registry-logins",
                                                   help="Let the token store registry logins (workspace:update)"),
        token_name: Optional[str] = typer.Option(None, "--token-name"),
        token_days: Optional[int] = typer.Option(None, "--token-days", help="Token expiry in days"),
        new_token: bool = typer.Option(False, "--new-token", help="Don't reuse a saved token"),
        save_admin: bool = typer.Option(True, "--save-admin/--no-save-admin",
                                        help="Save the admin token as profile 'admin'"),
        registry: Optional[str] = typer.Option(None, "--registry", help="Also store a login for this registry"),
        registry_user: Optional[str] = typer.Option(None, "--registry-user",
                                                    help="Registry username (password: $ADHARA_REGISTRY_PASSWORD)"),
        claude: Optional[bool] = typer.Option(None, "--claude/--no-claude",
                                              help="Install Claude Code skills + MCP server"),
        smoke_test: Optional[bool] = typer.Option(None, "--smoke-test/--no-smoke-test",
                                                  help="Deploy a tiny app to verify the setup"),
        keep_test_app: bool = typer.Option(False, "--keep-test-app"),
        yes: bool = typer.Option(False, "--yes", "-y",
                                 help="Non-interactive: never prompt, use defaults (automatic without a TTY)"),
    ):
        """Set up an account on an engine for the CLI and AI tools — interactive or fully scripted.

        \b
        Interactive:        adhara-engine setup
        Local engine:       adhara-engine setup --url http://localhost -y --tenant acme --email me@acme.com
        Server (via SSH):   adhara-engine setup --url http://203.0.113.7 --ssh ubuntu@203.0.113.7 \\
                              --ssh-key ~/.ssh/adhara.pem --tenant acme --email me@acme.com -y
        """
        from adhara_engine_cli.commands_ai import TOKEN_PRESETS

        if preset not in TOKEN_PRESETS:
            err_console.print(f"[red]Unknown preset '{preset}'[/red] ({', '.join(TOKEN_PRESETS)})")
            raise typer.Exit(2)
        interactive = not yes and sys.stdin.isatty()
        opts = dict(locals())
        opts["interactive"] = interactive
        if not interactive and not yes:
            err_console.print("[dim]No terminal: running non-interactively (defaults; pass flags).[/dim]")
        try:
            summary = run_setup(opts)
        except SetupError as e:
            err_console.print(f"\n[red]Setup stopped:[/red] {e}")
            if is_json_mode():
                print_json({"status": "error", "error": str(e)})
            raise typer.Exit(1)
        except EngineAPIError as e:
            err_console.print(f"\n[red]Setup stopped:[/red] API {e.status_code}: {e.detail}")
            raise typer.Exit(1)

        summary["status"] = "ok"
        if is_json_mode():
            print_json(summary)
            return
        ws = summary["workspace"]
        console.print("\n[bold green]Setup complete[/bold green]")
        console.print(f"  Engine:     {summary['url']}")
        console.print(f"  Workspace:  {ws}")
        console.print(f"  Profile:    {summary['profile']} (token {summary['token_prefix']}…)")
        console.print(f"  Site URLs:  SITE.{ws.split('/')[1]}.{ws.split('/')[0]}.{summary['platform_domain']}")
        if summary.get("domain_action"):
            console.print(f"  [yellow]To do:[/yellow]      {summary['domain_action']}")
        console.print("\n[bold]Try it[/bold]")
        console.print(f"  adhara-engine app up {ws} hello ./my-app -r python")
        console.print(f"  adhara-engine app up {ws} tool-2 -i ghcr.io/org/tool:1.0 -p 3000")
        console.print(f"  adhara-engine run {ws} -i alpine:3.20 -- echo hi")
        console.print(f"  adhara-engine domain add {ws}/hello app.example.com")
        console.print("  Or ask Claude: \"deploy a small status page to the engine\"\n")

    @app.command("whoami")
    def whoami():
        """Show the engine, profile, identity and permissions in use."""
        def _run():
            c = get_client()
            me = c.whoami()
            info = c.engine_info()
            out = {"profile": config.active_profile_name(), "url": c.base_url,
                   "default_workspace": config.default_workspace(), "engine": info, "identity": me}
            if is_json_mode():
                print_json(out)
                return
            console.print(f"\n[bold]{c.base_url}[/bold]  (profile '{out['profile']}')")
            console.print(f"  Identity:   {me.get('token_name') or me.get('email') or me.get('sub')} "
                          f"[{me.get('auth')}]")
            if out["default_workspace"]:
                console.print(f"  Workspace:  {out['default_workspace']}")
            if info:
                console.print(f"  Site URLs:  {info.get('site_hostname_pattern')}"
                              + ("  (https)" if info.get("sites_https") else ""))
            for m in me.get("memberships") or []:
                console.print(f"  {'Owner role' if me.get('auth') == 'api_token' else 'Role'}: {m['role']} on {m['resource_type']} {m.get('resource_id') or ''}")
            for sc in me.get("scopes") or []:
                if isinstance(sc, dict):
                    console.print(f"  Scope:      {sc.get('resource_type')} {sc.get('resource_id')}: "
                                  f"{', '.join(sc.get('permissions') or [])}")
            console.print()
        handle(_run)

    profile_app = typer.Typer(help="Saved engine connections (URL + token + default workspace).")
    app.add_typer(profile_app, name="profile")

    @profile_app.command("list")
    def profile_list():
        """List saved profiles."""
        data = config.load()
        rows = [{"name": n + (" *" if n == data["current"] else ""), "url": p.get("url"),
                 "workspace": p.get("workspace") or "",
                 "token": (p.get("token") or "")[:16] + "…" if p.get("token") else ""}
                for n, p in data["profiles"].items()]
        print_table([("name", "Profile"), ("url", "URL"), ("workspace", "Workspace"), ("token", "Token")],
                    rows, f"Profiles ({config.config_path()})")

    @profile_app.command("use")
    def profile_use(name: str = typer.Argument(...)):
        """Make a profile the default."""
        handle(lambda: (config.use_profile(name), console.print(f"[green]Now using profile '{name}'[/green]")))

    @profile_app.command("remove")
    def profile_remove(name: str = typer.Argument(...)):
        """Forget a profile (the token itself stays valid; revoke it with `token revoke`)."""
        config.remove_profile(name)
        console.print(f"[green]Removed profile '{name}'[/green]")
