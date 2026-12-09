"""MCP server exposing Adhara Engine to AI assistants (Claude Code, Claude Desktop, ...).

Run with `adhara-engine mcp` (stdio) or `adhara-engine mcp --http` (streamable
HTTP on 127.0.0.1:8765/mcp). It talks to the engine's REST API with the same
URL/token as the CLI, so the token's scopes bound what the AI can do.

Site references are "tenant/workspace/site" or a site UUID; workspace
references are "tenant/workspace" or a workspace UUID.
"""

from __future__ import annotations

import asyncio
import functools
import logging
from typing import Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from adhara_engine_cli import agent_ops, config
from adhara_engine_cli.commands_storage import connection_body, find_mount, storage_ref
from adhara_engine_cli.client import JOB_TERMINAL, EngineAPIError, EngineClient

Runtime = Literal["python", "node", "static", "shell"]

INSTRUCTIONS = """\
Adhara Engine hosts containerised apps ("sites") grouped as tenant/workspace/site,
and runs one-off programs ("jobs").

Typical flows:
- Ship or change an app: deploy_app (files + runtime) creates-or-updates the site
  and waits for the build. To edit a running app, read_source, change the files,
  and deploy_app/push_source the full new file set.
- Run an existing container image (public or private registry): deploy_app with image;
  private registries need a login (list_registry_logins / set_registry_login).
- Rebuild from git, or re-pull an image's tag: deploy_site. Undo a bad release: rollback_site
  (list_releases shows the versions; preview_only=True shows what would change). Deploys are
  health-checked: a new version that doesn't come up is swapped back out automatically.
- Old releases are cleaned up by a retention policy (get_cleanup_policy / set_cleanup_policy;
  pin_release keeps one forever). A cleaned-up release can't be rolled back to.
- Storage: list_storage shows a workspace's volumes, host folders and S3/GCS buckets;
  add_storage creates one (check_storage tests it). mount_storage attaches it to a site as a
  folder (mode "mount") or, for buckets, as credentials in env vars (mode "env"; the app uses
  the S3/GCS SDK). Files written outside a mounted folder are lost when the container is
  replaced, so give apps that keep data a volume. Mounts apply on restart (restart=True).
- Custom domains: add_domain returns DNS records for the user to create; verify_domain
  checks them. Each site also has a platform hostname (see below).
- Debug: get_site (status, current deployment), get_logs, get_pipeline, exec_in_site.
- Run a small program once: run_program (files or an image), returns output + exit code.

A generated Dockerfile is used when the files contain none: runtime python
installs requirements.txt; node runs npm install; static serves files with
nginx; shell runs on alpine. Programs must listen on $PORT (container_port,
default 8080). Never put secrets in files; use set_env.
"""


def _compact_site(site: dict) -> dict:
    keys = ("id", "name", "slug", "status", "source_type", "source_url", "container_port",
            "host_port", "health_check_path", "deploy_target", "current_deployment_id", "health_status",
            "build_driver", "updated_at")
    return {k: site[k] for k in keys if k in site}


def build_server(base_url: str | None = None, token: str | None = None,
                 read_only: bool = False) -> MCPServer:
    # httpx logs every request at INFO; keep the MCP client's stderr readable.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    client = EngineClient(base_url, token)
    default_ws = config.default_workspace()
    instructions = INSTRUCTIONS
    if default_ws:
        instructions += (f"\nDefault workspace: {default_ws} — tools use it when `workspace` is "
                         f"omitted; site refs inside it are '{default_ws}/SITE'.")
    try:
        info = client.engine_info()
    except Exception:
        info = {}
    if info.get("platform_domain"):
        instructions += (f"\nSites are served at {'https' if info.get('sites_https') else 'http'}://"
                         f"{info.get('site_hostname_pattern')}.")

    def ws_ref(workspace: str | None) -> str:
        if workspace:
            return workspace
        if default_ws:
            return default_ws
        raise ValueError("Pass workspace ('tenant/workspace'); this profile has no default workspace")

    mcp = MCPServer(
        name="adhara-engine",
        title="Adhara Engine",
        description="Deploy, change, debug and run programs on an Adhara Engine instance.",
        instructions=instructions,
        version="0.2.0",
        log_level="WARNING",
    )

    def tool(*, read: bool = False, destructive: bool = False, idempotent: bool = False,
             title: str | None = None):
        """Register a tool unless it mutates and the server is read-only.

        Wraps the sync HTTP client in a thread and turns API errors into tool errors.
        """
        def decorator(fn):
            if read_only and not read:
                return fn

            @functools.wraps(fn)
            async def wrapper(*args, **kwargs):
                try:
                    return await asyncio.to_thread(fn, *args, **kwargs)
                except EngineAPIError as e:
                    raise ToolError(f"Engine API {e.status_code}: {e.detail}") from e
                except ValueError as e:
                    raise ToolError(str(e)) from e

            ann = ToolAnnotations(title=title, read_only_hint=read,
                                  destructive_hint=destructive if not read else False,
                                  idempotent_hint=idempotent or read, open_world_hint=False)
            mcp.tool(annotations=ann)(wrapper)
            return fn
        return decorator

    def wait_summary(run_id: str, timeout: int, path: str | None = None) -> dict:
        run = client.wait_pipeline(run_id, timeout=timeout)
        out = agent_ops.summarize_pipeline(run)
        if out["status"] not in ("succeeded", "failed", "cancelled"):
            out["note"] = f"Still {out['status']} after {timeout}s; call get_pipeline later."
        if path and (url := agent_ops.site_url(path, client)):
            out["url"] = url
        return out

    def path_of(ref: str, site: dict) -> str:
        return ref if ref.count("/") == 2 else agent_ops.site_path(client, site)

    # ── Discovery ───────────────────────────────────────────────────────

    def _workspace_entry(ws: dict, prefix: str | None = None) -> dict:
        prefix = prefix or str(ws["id"])
        return {
            "workspace": prefix, "workspace_id": ws["id"],
            "sites": [{"ref": f"{prefix}/{s['slug']}" if "/" in prefix else s["id"], "id": s["id"],
                       "status": s.get("status"), "host_port": s.get("host_port")}
                      for s in client.list_sites(ws["id"])],
        }

    @tool(read=True, title="Engine overview")
    def engine_overview() -> dict:
        """Engine health plus the workspaces and sites this token can reach. Start here."""
        out: dict = {"engine": client.health(), "base_url": client.base_url}
        try:
            out["workspaces"] = [
                _workspace_entry(w, f"{t['slug']}/{w['slug']}")
                for t in client.list_tenants() for w in client.list_workspaces(t["id"])
            ]
            return out
        except EngineAPIError as e:
            if e.status_code != 403:
                raise
        # Scoped token: list what its own scopes grant.
        out["scoped_token"] = True
        try:
            mine = client.whoami()
        except EngineAPIError:  # older engine without /me
            mine = next((t for t in client.list_tokens()
                         if client.token and client.token.startswith(t["token_prefix"])), None)
        workspaces, sites = [], []
        for sc in (mine or {}).get("scopes") or []:
            if not isinstance(sc, dict):
                continue
            try:
                if sc.get("resource_type") == "workspace":
                    workspaces.append(_workspace_entry(client.get_workspace(sc["resource_id"])))
                elif sc.get("resource_type") == "site":
                    sites.append(_compact_site(client.get_site(sc["resource_id"])))
            except EngineAPIError:
                continue
            if sc.get("permissions"):
                out.setdefault("permissions", sorted(set(out.get("permissions", [])) | set(sc["permissions"])))
        out["workspaces"], out["sites"] = workspaces, sites
        if default_ws:
            out["default_workspace"] = default_ws
        return out

    @tool(read=True, title="List sites")
    def list_sites(workspace: str | None = None) -> list[dict]:
        """List sites in a workspace ("tenant/workspace" or UUID)."""
        ws = agent_ops.workspace_ref(client, ws_ref(workspace))
        return [_compact_site(s) for s in client.list_sites(ws["id"])]

    @tool(read=True, title="Get site")
    def get_site(site: str) -> dict:
        """Site config, container status, recent deployments and pipeline runs."""
        s = agent_ops.site_ref(client, site)
        out = {"site": _compact_site(s)}
        try:
            out["container"] = client.site_status(s["id"])
        except EngineAPIError as e:
            out["container"] = {"error": e.detail}
        out["deployments"] = [
            {k: d.get(k) for k in ("id", "version", "status", "image_tag", "source_ref",
                                   "created_at", "deployed_at")}
            for d in client.list_deployments(s["id"])[:5]
        ]
        out["pipelines"] = client.list_pipelines(s["id"])[:5]
        if url := agent_ops.site_url(path_of(site, s), client):
            out["url"] = url
        return out

    @tool(read=True, title="Site logs")
    def get_logs(site: str, tail: int = 200) -> str:
        """Last N lines of the site's container logs."""
        s = agent_ops.site_ref(client, site)
        res = client.site_logs(s["id"], tail=min(max(tail, 1), 2000))
        lines = res.get("lines") or res.get("logs") or []
        return "\n".join(lines) if isinstance(lines, list) else str(lines)

    @tool(read=True, title="Get pipeline")
    def get_pipeline(pipeline_run_id: str, wait_seconds: int = 0) -> dict:
        """Status of a build/deploy pipeline, with logs of failed stages.
        wait_seconds>0 waits (up to 600) for it to finish first."""
        if wait_seconds > 0:
            return wait_summary(pipeline_run_id, min(wait_seconds, 600))
        return agent_ops.summarize_pipeline(client.get_pipeline(pipeline_run_id))

    @tool(read=True, title="Read source")
    def read_source(site: str, path: str | None = None, upload_id: str | None = None) -> dict:
        """Files of the site's uploaded source (latest upload unless upload_id).
        Give path to read one file. Binary files come back base64-encoded."""
        s = agent_ops.site_ref(client, site)
        return client.read_source(s["id"], upload_id=upload_id, path=path)

    @tool(read=True, title="Get environment variables")
    def get_env(site: str, reveal: bool = False) -> dict:
        """Environment variable names of a site. Values are masked unless reveal is true;
        only reveal when you need the actual value (it may be a secret)."""
        s = agent_ops.site_ref(client, site)
        res = client.list_env(s["id"])
        if reveal:
            return res
        mask = lambda env: {k: f"<set, {len(str(v))} chars>" for k, v in (env or {}).items()}  # noqa: E731
        return {"runtime_env": mask(res.get("runtime_env")), "build_env": mask(res.get("build_env"))}

    @tool(read=True, title="Get job")
    def get_job(job_id: str, wait_seconds: int = 0) -> dict:
        """Status, exit code and output of a program run; wait_seconds<=120 long-polls."""
        return client.get_job(job_id, wait=min(max(wait_seconds, 0), 120))

    @tool(read=True, title="List jobs")
    def list_jobs(workspace: str | None = None, limit: int = 20) -> list[dict]:
        """Recent program runs in a workspace."""
        ws = agent_ops.workspace_ref(client, ws_ref(workspace))
        return client.list_jobs(ws["id"], limit=limit)

    # ── Changing things ─────────────────────────────────────────────────

    @tool(idempotent=True, title="Deploy app from files or image")
    def deploy_app(
        slug: str,
        workspace: str | None = None,
        files: list[dict] | None = None,
        image: str | None = None,
        runtime: Runtime | None = None,
        start_command: str | None = None,
        container_port: int = 8080,
        health_check_path: str = "/",
        env: dict[str, str] | None = None,
        wait: bool = True,
        timeout_seconds: int = 600,
    ) -> dict:
        """Create or update the app WORKSPACE/SLUG and deploy it, from files OR a registry image.

        files: [{"path": "app.py", "content": "..."}] (add "encoding": "base64" for binary,
        "executable": true for scripts). Send the complete file set: it replaces the previous
        source. Include a Dockerfile, or set runtime (python|node|static|shell) and optionally
        start_command. The program must listen on $PORT (= container_port).

        image: e.g. "ghcr.io/org/tool:1.4" or "nginx:1.27". Pulled on every deploy (so :latest
        picks up new pushes) and recorded by digest so rollbacks are exact. Set container_port
        to the port the image listens on. Private registries need a stored login
        (list_registry_logins / set_registry_login).

        Deploy another instance of a tool by using the same files/image under a new slug.
        Returns the pipeline result (and URL) when wait is true.
        """
        if bool(files) == bool(image):
            raise ValueError("Give exactly one of files or image")
        ws = agent_ops.workspace_ref(client, ws_ref(workspace))
        res = client.upsert_app(ws["id"], slug, files, image=image, runtime=runtime,
                                start_command=start_command, container_port=container_port,
                                health_check_path=health_check_path, env=env)
        out = {k: res.get(k) for k in ("site_id", "slug", "created", "source_type", "image",
                                       "dockerfile_generated", "pipeline_run_id", "hostname", "host_port")}
        if res.get("upload"):
            out["upload_id"] = res["upload"]["id"]
        if wait and res.get("pipeline_run_id"):
            tenant = res["hostname"].split(".")[2]
            out["pipeline"] = wait_summary(res["pipeline_run_id"], min(timeout_seconds, 1800),
                                           f"{tenant}/{ws['slug']}/{slug}")
            out["host_port"] = client.get_site(res["site_id"]).get("host_port")
        return out

    @tool(read=True, title="List registry logins")
    def list_registry_logins(workspace: str | None = None) -> list[dict]:
        """Container registries the engine can pull private images from for this workspace
        (its own logins plus tenant-wide ones). Passwords are never returned."""
        ws = agent_ops.workspace_ref(client, ws_ref(workspace))
        return client.list_registry_credentials(workspace_id=str(ws["id"]))

    @tool(idempotent=True, title="Store registry login")
    def set_registry_login(registry: str, username: str, password: str,
                           workspace: str | None = None, verify: bool = True) -> dict:
        """Store a login for a private registry (docker.io, ghcr.io, ECR, Artifact Registry,
        self-hosted) for this workspace, after testing it. Only use credentials the user gave
        you for this purpose; prefer a read-only pull token. Never echo the password back."""
        ws = agent_ops.workspace_ref(client, ws_ref(workspace))
        return client.set_registry_credential(registry, username, password, verify=verify,
                                              workspace_id=str(ws["id"]))

    @tool(destructive=True, idempotent=True, title="Remove registry login")
    def remove_registry_login(registry: str, workspace: str | None = None) -> dict:
        """Delete this workspace's stored login for a registry (tenant-wide logins are untouched)."""
        ws = agent_ops.workspace_ref(client, ws_ref(workspace))
        return client.delete_registry_credential(registry, workspace_id=str(ws["id"]))

    # ── Storage ──────────────────────────────────────────────

    def _storage(ref: str, workspace: str | None) -> dict:
        if "/" not in ref and not agent_ops._is_uuid(ref):
            ref = f"{ws_ref(workspace)}/{ref}"
        return storage_ref(client, ref)

    @tool(read=True, title="List storage")
    def list_storage(workspace: str | None = None) -> dict:
        """Storage connections this workspace's sites can mount (its own and tenant-wide):
        Docker volumes, host folders, S3 and GCS buckets, with their last check and which
        sites use them. Also says whether buckets can be mounted as folders on this engine."""
        ws = agent_ops.workspace_ref(client, ws_ref(workspace))
        caps = client.storage_capabilities()
        return {
            "connections": client.list_storage(str(ws["id"])),
            "bucket_folder_mounts": bool(caps["bucket_mounts"].get("enabled")),
            "host_folders_allowed": caps["kinds"]["host_path"].get("roots") or [],
        }

    @tool(title="Add storage connection")
    def add_storage(
        name: str,
        kind: Literal["volume", "host_path", "s3", "gcs"],
        workspace: str | None = None,
        bucket: str | None = None,
        prefix: str | None = None,
        provider: str | None = None,
        endpoint: str | None = None,
        region: str | None = None,
        access_key_id: str | None = None,
        secret_access_key: str | None = None,
        service_account_json: str | None = None,
        path: str | None = None,
        description: str | None = None,
        tenant_wide: bool = False,
    ) -> dict:
        """Create a storage connection, then test it.
        - volume: persistent Docker volume (nothing else needed). Use for app data.
        - host_path: an existing folder on the engine host (path; platform admins only).
        - s3: bucket (+ region, or endpoint+provider for R2/MinIO/Wasabi/…: provider is one of
          AWS, Cloudflare, Minio, Wasabi, DigitalOcean, Backblaze, GCS, Ceph, Other);
          access_key_id+secret_access_key, or neither to use the host's IAM role.
        - gcs: bucket + service_account_json (the key file's contents), or none for the host's identity.
        Only use credentials the user gave you for this; never echo secrets back."""
        ws = agent_ops.workspace_ref(client, ws_ref(workspace))
        body = connection_body(kind, path=path, bucket=bucket, prefix=prefix, provider=provider,
                               endpoint=endpoint, region=region, access_key_id=access_key_id,
                               secret_access_key=secret_access_key, service_account_json=service_account_json)
        body.update({"name": name, "kind": kind, "description": description})
        return client.create_storage(str(ws["id"]), body, tenant_id=ws["tenant_id"] if tenant_wide else None)

    @tool(idempotent=True, title="Update storage connection")
    def update_storage(
        storage: str,
        workspace: str | None = None,
        bucket: str | None = None,
        prefix: str | None = None,
        provider: str | None = None,
        endpoint: str | None = None,
        region: str | None = None,
        cache_mode: Literal["off", "minimal", "writes", "full"] | None = None,
        access_key_id: str | None = None,
        secret_access_key: str | None = None,
        service_account_json: str | None = None,
        use_host_credentials: bool = False,
        description: str | None = None,
    ) -> dict:
        """Change a connection (by name in the workspace, tenant/workspace/name or id). Only
        the fields given change; credentials are kept unless new ones are given or
        use_host_credentials=True. Sites using it pick the change up when restarted."""
        conn = _storage(storage, workspace)
        body = connection_body(conn["kind"], bucket=bucket, prefix=prefix, provider=provider, endpoint=endpoint,
                               region=region, cache_mode=cache_mode, access_key_id=access_key_id,
                               secret_access_key=secret_access_key, service_account_json=service_account_json,
                               host_credentials=use_host_credentials)
        if description is not None:
            body["description"] = description
        return client.update_storage(conn["id"], body)

    @tool(read=True, title="Check storage")
    def check_storage(storage: str, workspace: str | None = None) -> dict:
        """Test that the engine can reach a storage connection with its credentials."""
        return client.check_storage(_storage(storage, workspace)["id"])

    @tool(destructive=True, title="Remove storage connection")
    def remove_storage(storage: str, workspace: str | None = None, delete_data: bool = False) -> dict:
        """Remove a connection that no site mounts. Buckets and host folders are not touched;
        delete_data=True also deletes a volume's files permanently — only when the user asked."""
        return client.delete_storage(_storage(storage, workspace)["id"], delete_data=delete_data)

    @tool(read=True, title="List site storage")
    def list_mounts(site: str) -> list[dict]:
        """Storage mounted on a site, the env vars the app gets for each, and whether the
        running container has it yet (applied)."""
        s = agent_ops.site_ref(client, site)
        return client.list_mounts(s["id"])

    @tool(title="Mount storage on site")
    def mount_storage(
        site: str,
        storage: str,
        mount_path: str | None = None,
        mode: Literal["mount", "env"] = "mount",
        sub_path: str = "",
        read_only: bool = False,
        env_prefix: str | None = None,
        standard_env: bool = True,
        restart: bool = True,
    ) -> dict:
        """Attach storage (name in the site's workspace, or id) to a site.
        mode "mount": files at mount_path in the container (default /mnt/<name>); sub_path
        uses one folder of the storage (give each site its own when sharing). Buckets need
        the engine's rclone plugin for this (list_storage says).
        mode "env" (buckets only): <PREFIX>_BUCKET, _ACCESS_KEY_ID, … env vars, plus the
        standard AWS_* / GOOGLE_APPLICATION_CREDENTIALS when standard_env.
        restart=True restarts the site now (health-checked) so the app sees it."""
        s = agent_ops.site_ref(client, site)
        body = {"storage": storage, "mode": mode, "sub_path": sub_path, "read_only": read_only,
                "env_prefix": env_prefix, "standard_env": standard_env and mode == "env", "restart": restart}
        if mode == "mount":
            name = client.get_storage(storage)["name"] if agent_ops._is_uuid(storage) else storage
            body["mount_path"] = mount_path or f"/mnt/{name}"
        return client.add_mount(s["id"], body)

    @tool(destructive=True, title="Unmount storage from site")
    def unmount_storage(site: str, mount: str, restart: bool = True) -> dict:
        """Detach storage from a site (by mount path, env prefix, storage name or mount id).
        The data is kept. restart=True applies it now."""
        s = agent_ops.site_ref(client, site)
        m = find_mount(client.list_mounts(s["id"]), mount)
        res = client.remove_mount(s["id"], m["id"], restart=restart)
        res["removed"] = {"storage": m["storage"]["name"], "mount_path": m["mount_path"], "env_prefix": m["env_prefix"]}
        return res

    @tool(title="Push source to existing site")
    def push_source(site: str, files: list[dict], runtime: Runtime | None = None,
                    start_command: str | None = None, deploy: bool = True,
                    wait: bool = True, timeout_seconds: int = 600) -> dict:
        """Replace an existing site's source with files and (by default) rebuild + deploy.
        Same file format as deploy_app. Switches git-based sites to uploaded source."""
        s = agent_ops.site_ref(client, site)
        res = client.push_source_files(s["id"], files, runtime=runtime,
                                       start_command=start_command, deploy=deploy)
        if wait and res.get("pipeline_run_id"):
            res["pipeline"] = wait_summary(str(res["pipeline_run_id"]), min(timeout_seconds, 1800),
                                           path_of(site, s))
        return res

    @tool(title="Create site")
    def create_site(name: str,
                    source_type: Literal["git_repo", "docker_image", "docker_registry", "upload"],
                    workspace: str | None = None,
                    source_url: str | None = None, container_port: int = 3000,
                    health_check_path: str = "/") -> dict:
        """Create a site from a git repo URL or docker image (use deploy_app for files)."""
        ws = agent_ops.workspace_ref(client, ws_ref(workspace))
        return _compact_site(client.create_site(ws["id"], name, source_type, source_url,
                                                container_port=container_port,
                                                health_check_path=health_check_path))

    @tool(title="Rebuild and deploy")
    def deploy_site(site: str, wait: bool = True, timeout_seconds: int = 900) -> dict:
        """Rebuild the site from its configured source (git/upload/image) and deploy."""
        s = agent_ops.site_ref(client, site)
        res = client.deploy_site(s["id"])
        if wait:
            return wait_summary(res["pipeline_run_id"], min(timeout_seconds, 1800), path_of(site, s))
        return res

    @tool(read=True, title="List releases")
    def list_releases(site: str, limit: int = 15) -> list:
        """A site's versions, newest first: status (live / rolled_back / failed), what
        made each one (build, restart, rollback), when, its image, which env var names
        changed, and whether it can be rolled back to. Values of env vars are never shown."""
        s = agent_ops.site_ref(client, site)
        return client.list_releases(s["id"], limit=limit)

    @tool(read=True, title="Release cleanup plan")
    def get_cleanup_policy(site: str | None = None) -> dict:
        """The release cleanup (retention) policy and, for a site, which releases it keeps
        and why (live, pinned, last N, daily/weekly/monthly, last N days) and which the
        next cleanup removes. Without `site`: the platform-wide default policy.
        Cleaned-up releases can no longer be rolled back to."""
        if site:
            s = agent_ops.site_ref(client, site)
            return client.get_site_retention(s["id"])
        return client.get_platform_retention()

    @tool(idempotent=True, title="Set release cleanup policy")
    def set_cleanup_policy(
        site: str | None = None,
        keep_last: int | None = None,
        keep_within_days: int | None = None,
        keep_daily: int | None = None,
        keep_weekly: int | None = None,
        keep_monthly: int | None = None,
        max_age_days: int | None = None,
        enabled: bool | None = None,
        inherit: bool = False,
    ) -> dict:
        """Change how many old releases (and their images) are kept. With `site`, sets that
        site's overrides (inherit=True drops them and follows the platform policy); without,
        changes the platform default (needs platform admin). Only the values given change.
        keep_last must be at least 1; 0 turns any other rule off. Returns the resulting plan — show the
        user what will be cleaned up, as that cannot be undone."""
        values = {k: v for k, v in {
            "keep_last": keep_last, "keep_within_days": keep_within_days, "keep_daily": keep_daily,
            "keep_weekly": keep_weekly, "keep_monthly": keep_monthly, "max_age_days": max_age_days,
            "enabled": enabled,
        }.items() if v is not None}
        if site:
            s = agent_ops.site_ref(client, site)
            return client.set_site_retention(s["id"], None if inherit else values, replace=False)
        return client.set_platform_retention(values)

    @tool(destructive=True, title="Clean up old releases")
    def cleanup_releases(site: str | None = None, dry_run: bool = True) -> dict:
        """Apply the cleanup policy now: delete images and uploaded sources of releases it
        doesn't keep. Defaults to dry_run=True (report only); confirm with the user before
        dry_run=False. Without `site`: every site (platform admin). Cleanup also runs hourly
        and after each deploy."""
        if site:
            s = agent_ops.site_ref(client, site)
            return client.run_site_retention(s["id"], dry_run=dry_run)
        return client.run_platform_retention(dry_run=dry_run)

    @tool(idempotent=True, title="Pin release")
    def pin_release(site: str, version: int, pinned: bool = True) -> dict:
        """Pin a release so cleanup never removes it — e.g. a known-good version to keep as
        a rollback point. pinned=False unpins."""
        s = agent_ops.site_ref(client, site)
        return client.pin_release(s["id"], version, pinned=pinned)

    @tool(destructive=True, title="Roll back")
    def rollback_site(site: str, version: int | None = None, restore_env: bool = True,
                      preview_only: bool = False, wait: bool = True) -> dict:
        """Put back an earlier release: its image (no rebuild) and the config it ran with
        (port, health check path and, unless restore_env=False, its env vars).
        Default target: the previous good release. preview_only=True returns what would
        change without doing it — show that to the user before rolling back production.
        Rollbacks are health-checked: if the old release doesn't come up, the current one
        keeps serving."""
        s = agent_ops.site_ref(client, site)
        if preview_only:
            return client.rollback_preview(s["id"], version=version, restore_env=restore_env)
        res = client.rollback_site(s["id"], version=version, restore_env=restore_env)
        if wait:
            res["pipeline"] = wait_summary(res["pipeline_run_id"], 600, path_of(site, s))
        return res

    @tool(idempotent=True, title="Restart site")
    def restart_site(site: str) -> dict:
        """Restart the site's container from its current image (no rebuild)."""
        s = agent_ops.site_ref(client, site)
        return client.restart_site(s["id"])

    @tool(destructive=True, idempotent=True, title="Stop site")
    def stop_site(site: str) -> dict:
        """Stop the site's container (it stays configured; deploy/restart to bring it back)."""
        s = agent_ops.site_ref(client, site)
        return client.stop_site(s["id"])

    @tool(idempotent=True, title="Set environment variables")
    def set_env(site: str, vars: dict[str, str], scope: Literal["runtime", "build"] = "runtime",
                restart: bool = True) -> dict:
        """Set environment variables (merged with existing). Restarts the site so they
        take effect, unless restart is false. Build-scope vars need deploy_site."""
        s = agent_ops.site_ref(client, site)
        for k, v in vars.items():
            client.set_env(s["id"], k, v, scope=scope)
        out: dict = {"set": sorted(vars)}
        if restart and scope != "build":
            out["restart"] = client.restart_site(s["id"])
        return out

    @tool(destructive=True, title="Exec in site container")
    def exec_in_site(site: str, command: list[str] | str, timeout_seconds: int = 30,
                     workdir: str | None = None) -> dict:
        """Run a command inside the site's running container (like docker exec).
        command is an argv list, or a string run with `sh -c`. Changes made this way are
        lost on the next deploy; change the source for anything permanent."""
        s = agent_ops.site_ref(client, site)
        return client.exec_in_site(s["id"], command, timeout=min(timeout_seconds, 300),
                                   workdir=workdir)

    @tool(read=True, title="List domains")
    def list_domains(site: str) -> list[dict]:
        """Hostnames a site answers on: its platform hostname plus custom domains, with the
        DNS records each custom domain needs and whether DNS already points at the engine."""
        s = agent_ops.site_ref(client, site)
        return client.list_domains(s["id"])

    @tool(idempotent=True, title="Add custom domain")
    def add_domain(site: str, domain: str) -> dict:
        """Serve a site on a custom domain (e.g. app.example.com). Routing applies immediately
        (the site restarts from its current image) and HTTPS is issued automatically once DNS
        points at the engine. Returns the DNS records the user must create at their DNS provider
        — show them to the user; you cannot create DNS records."""
        s = agent_ops.site_ref(client, site)
        return client.add_domain(s["id"], domain)

    @tool(read=True, title="Verify custom domain")
    def verify_domain(site: str, domain: str) -> dict:
        """Check whether a custom domain's DNS points at the engine yet."""
        s = agent_ops.site_ref(client, site)
        return client.verify_domain(s["id"], domain)

    @tool(destructive=True, idempotent=True, title="Remove custom domain")
    def remove_domain(site: str, domain: str) -> dict:
        """Stop serving a site on a custom domain."""
        s = agent_ops.site_ref(client, site)
        return client.remove_domain(s["id"], domain)

    @tool(title="Run a program")
    def run_program(
        workspace: str | None = None,
        files: list[dict] | None = None,
        image: str | None = None,
        runtime: Runtime | None = None,
        command: list[str] | str | None = None,
        env: dict[str, str] | None = None,
        timeout_seconds: int = 300,
        memory_mb: int = 512,
        network: bool = True,
        name: str = "job",
        wait: bool = True,
    ) -> dict:
        """Run a program once in an isolated, resource-limited container; return its output.

        Give files (+ runtime, e.g. python, and command such as ["python", "main.py"]) or an
        image (e.g. "alpine:3.20", or a private one with a stored registry login) with a command.
        network=false cuts all network access.
        Returns status (succeeded/failed/timed_out), exit_code and logs (stdout+stderr).
        """
        if bool(files) == bool(image):
            raise ValueError("Give exactly one of files or image")
        ws = agent_ops.workspace_ref(client, ws_ref(workspace))
        job = client.create_job(ws["id"], name=name, files=files, image=image, runtime=runtime,
                                command=command, env=env or {}, timeout_seconds=timeout_seconds,
                                memory_mb=memory_mb, network=network, wait=60 if wait else 0)
        if wait and job["status"] not in JOB_TERMINAL:
            job = client.wait_job(job["id"], timeout=timeout_seconds + 600)
        keep = ("id", "status", "exit_code", "logs", "error", "image_ref", "started_at", "finished_at")
        out = {k: job.get(k) for k in keep}
        if job.get("status") == "failed" and not job.get("logs"):
            out["build_logs"] = (job.get("build_logs") or "")[-6000:]
        return out

    @tool(destructive=True, idempotent=True, title="Cancel job")
    def cancel_job(job_id: str) -> dict:
        """Cancel a pending or running program run."""
        return client.cancel_job(job_id)

    return mcp


def main() -> None:  # pragma: no cover - console entry point
    build_server().run("stdio")


if __name__ == "__main__":  # pragma: no cover
    main()
