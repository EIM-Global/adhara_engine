"""Storage commands: connections (`storage …`) and site mounts (`site mount …`).

Connections are named per workspace and referred to as tenant/workspace/name
(or by UUID). Sites mount them as a folder or get a bucket's credentials as env
vars.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Callable, Optional

import typer

from adhara_engine_cli import agent_ops
from adhara_engine_cli.client import EngineClient
from adhara_engine_cli.output import (
    console, err_console, is_json_mode, print_json, print_success, print_table,
)

KINDS = {"volume": "volume", "host-path": "host_path", "host_path": "host_path", "s3": "s3", "gcs": "gcs"}


# ── Helpers shared with the MCP server ───────────────────────


def storage_ref(client: EngineClient, ref: str) -> dict:
    """A connection by UUID or 'tenant/workspace/name'."""
    ref = ref.strip()
    if agent_ops._is_uuid(ref):
        return client.get_storage(ref)
    ws_path, _, name = ref.rpartition("/")
    if not ws_path or ws_path.count("/") != 1:
        raise ValueError(f"Expected a storage UUID or 'tenant/workspace/name', got '{ref}'")
    ws = agent_ops.workspace_ref(client, ws_path)
    for c in client.list_storage(ws["id"]):
        if c["name"] == name:
            return c
    raise ValueError(f"No storage named '{name}' in {ws_path} (see: adhara-engine storage list {ws_path})")


def connection_body(kind: str | None, *, path=None, bucket=None, prefix=None, provider=None, endpoint=None,
                    region=None, cache_mode=None, project_number=None, access_key_id=None,
                    secret_access_key=None, service_account_json=None, host_credentials=False) -> dict:
    """Request body (config + credentials) from flat options; only what was given."""
    config = {k: v for k, v in {
        "path": path, "bucket": bucket, "prefix": prefix, "provider": provider, "endpoint": endpoint,
        "region": region, "cache_mode": cache_mode, "project_number": project_number,
    }.items() if v is not None}
    body: dict = {"config": config}
    if host_credentials:
        body["credentials"] = {}
    elif access_key_id or secret_access_key:
        body["credentials"] = {"access_key_id": access_key_id or "", "secret_access_key": secret_access_key or ""}
    elif service_account_json:
        body["credentials"] = {"service_account_json": service_account_json}
    return body


def find_mount(mounts: list[dict], ref: str) -> dict:
    """A site mount by id, container path, env prefix or storage name."""
    hits = [m for m in mounts if ref in (m["id"], m.get("mount_path"), m.get("env_prefix"), m["storage"]["name"])]
    if len(hits) == 1:
        return hits[0]
    if not hits:
        raise ValueError(f"No mount '{ref}' on this site")
    raise ValueError(f"'{ref}' matches {len(hits)} mounts; use the mount path or id")


def describe_mount(m: dict) -> str:
    target = m["mount_path"] if m["mode"] == "mount" else f"{m['env_prefix']}_* env vars"
    extra = []
    if m.get("sub_path"):
        extra.append(f"sub folder {m['sub_path']}")
    if m.get("read_only"):
        extra.append("read-only")
    return f"{target} ← {m['storage']['name']}" + (f" ({', '.join(extra)})" if extra else "")


def _check_text(c: dict) -> str:
    lc = c.get("last_check") or {}
    if lc.get("ok") is None:
        return "not tested"
    return "OK" if lc["ok"] else "FAILED (see storage show)"


def _read_secret(value: str | None, env: str, prompt: str) -> str | None:
    if value == "-":
        return sys.stdin.read().strip()
    if value:
        return value
    if os.environ.get(env):
        return os.environ[env]
    if sys.stdin.isatty():
        return typer.prompt(prompt, hide_input=True)
    return None


def _print_conn(c: dict) -> None:
    if is_json_mode():
        print_json(c)
        return
    console.print(f"[bold]{c['name']}[/bold]  {c['kind']}  {c['location']}")
    if c.get("credentials_hint"):
        console.print(f"  credentials: {c['credentials_hint']}")
    lc = c.get("last_check") or {}
    if lc.get("ok") is not None:
        style = "green" if lc["ok"] else "red"
        console.print(f"  check: [{style}]{'OK' if lc['ok'] else 'FAILED'}[/{style}] {lc.get('message') or ''}")
    if c.get("mounts"):
        console.print("  mounted by: " + ", ".join(
            f"{m['site']} ({m['mount_path'] or m['env_prefix'] + '_*'})" for m in c["mounts"]))


def _print_restart(res: dict | None) -> None:
    if not res:
        return
    if res.get("restarted"):
        print_success(res["message"])
    else:
        err_console.print(f"[yellow]{res['message']}[/yellow]")


# ── Commands ─────────────────────────────────────────────────


def register(app: typer.Typer, site_app: typer.Typer, get_client: Callable[[], EngineClient],
             handle: Callable) -> None:
    storage_app = typer.Typer(help="Storage connections: volumes, host folders, S3 and GCS buckets.")
    app.add_typer(storage_app, name="storage")

    @storage_app.command("capabilities")
    def storage_capabilities():
        """What this engine can mount (bucket mounts need the rclone plugin)."""
        def _run():
            caps = get_client().storage_capabilities()
            if is_json_mode():
                print_json(caps)
                return
            rows = [{"kind": k, "available": "yes" if v["available"] else "no",
                     "modes": ", ".join(v["modes"]), "notes": ", ".join(v.get("roots") or [])}
                    for k, v in caps["kinds"].items()]
            print_table([("kind", "Kind"), ("available", "Available"), ("modes", "Modes"), ("notes", "Host folders")],
                        rows, title="Storage on this engine")
            bm = caps["bucket_mounts"]
            if bm.get("enabled"):
                err_console.print(f"Bucket mounts: enabled ({bm.get('name')})")
            else:
                err_console.print("Bucket mounts: not available. Buckets work as env-var credentials; to mount "
                                  f"them as folders run `make storage-plugin` ({caps['plugin_install']}) on the engine host.")
        handle(_run)

    @storage_app.command("list")
    def storage_list(workspace: str = typer.Argument(..., help="tenant/workspace or workspace UUID")):
        """List the storage a workspace's sites can use (its own and tenant-wide)."""
        def _run():
            c = get_client()
            ws = agent_ops.workspace_ref(c, workspace)
            conns = c.list_storage(ws["id"])
            if is_json_mode():
                print_json(conns)
                return
            rows = [{"name": x["name"] + (" (tenant)" if x["inherited"] else ""), "kind": x["kind"],
                     "location": x["location"], "creds": x.get("credentials_hint") or "",
                     "used": ", ".join(sorted({m["site"] for m in x["mounts"]})), "check": _check_text(x)}
                    for x in conns]
            print_table([("name", "Name"), ("kind", "Kind"), ("location", "Location"), ("creds", "Credentials"),
                         ("used", "Used by"), ("check", "Check")], rows, title=f"Storage — {workspace}")
        handle(_run)

    @storage_app.command("add")
    def storage_add(
        workspace: str = typer.Argument(..., help="tenant/workspace or workspace UUID"),
        name: str = typer.Argument(..., help="Name, e.g. uploads (lowercase, digits, dashes)"),
        kind: str = typer.Option(..., "--kind", "-k", help="volume | host-path | s3 | gcs"),
        path: Optional[str] = typer.Option(None, "--path", help="host-path: folder on the engine host"),
        bucket: Optional[str] = typer.Option(None, "--bucket", help="s3/gcs: bucket name"),
        prefix: Optional[str] = typer.Option(None, "--prefix", help="s3/gcs: limit to this folder in the bucket"),
        provider: Optional[str] = typer.Option(None, "--provider", help="s3: AWS, Cloudflare, Minio, Wasabi, DigitalOcean, Backblaze, GCS, Ceph, Other"),
        endpoint: Optional[str] = typer.Option(None, "--endpoint", help="s3: endpoint URL for S3-compatible stores"),
        region: Optional[str] = typer.Option(None, "--region", help="s3: region"),
        access_key_id: Optional[str] = typer.Option(None, "--access-key-id", help="s3: access key ID"),
        secret_access_key: Optional[str] = typer.Option(None, "--secret-access-key", help="s3: secret key ('-' reads stdin; default: $AWS_SECRET_ACCESS_KEY or a prompt)"),
        key_file: Optional[Path] = typer.Option(None, "--key-file", help="gcs: service-account JSON key file"),
        project_number: Optional[str] = typer.Option(None, "--project-number", help="gcs: project number"),
        host_credentials: bool = typer.Option(False, "--host-credentials", help="s3/gcs: no keys; use the engine host's IAM role / identity"),
        cache_mode: Optional[str] = typer.Option(None, "--cache-mode", help="s3/gcs folder mounts: off | minimal | writes | full"),
        description: Optional[str] = typer.Option(None, "--description", "-d"),
        tenant_wide: bool = typer.Option(False, "--tenant-wide", help="Share with every workspace in the tenant"),
        check: bool = typer.Option(True, "--check/--no-check", help="Test the connection after saving"),
    ):
        """Add a storage connection.

        Examples:
          adhara-engine storage add acme/prod data --kind volume
          adhara-engine storage add acme/prod media --kind s3 --bucket acme-media --region eu-west-1 --access-key-id AKIA…
          adhara-engine storage add acme/prod r2 --kind s3 --provider Cloudflare --endpoint https://<acct>.r2.cloudflarestorage.com --bucket files --access-key-id …
          adhara-engine storage add acme/prod assets --kind gcs --bucket acme-assets --key-file sa.json
          adhara-engine storage add acme/prod nas --kind host-path --path /srv/adhara/nas
        """
        def _run():
            k = KINDS.get(kind.lower())
            if not k:
                raise ValueError("--kind must be volume, host-path, s3 or gcs")
            secret = secret_access_key
            if k == "s3" and access_key_id and not host_credentials:
                secret = _read_secret(secret_access_key, "AWS_SECRET_ACCESS_KEY", "Secret access key")
            sa = key_file.read_text() if key_file else None
            body = connection_body(k, path=path, bucket=bucket, prefix=prefix, provider=provider,
                                   endpoint=endpoint, region=region, cache_mode=cache_mode,
                                   project_number=project_number, access_key_id=access_key_id,
                                   secret_access_key=secret, service_account_json=sa,
                                   host_credentials=False)
            body.update({"name": name, "kind": k, "description": description, "check": check})
            c = get_client()
            ws = agent_ops.workspace_ref(c, workspace)
            conn = c.create_storage(ws["id"], body, tenant_id=ws["tenant_id"] if tenant_wide else None)
            if not is_json_mode():
                print_success(f"Added {conn['kind']} storage '{conn['name']}'")
            _print_conn(conn)
            if not is_json_mode():
                err_console.print(f"Mount it: adhara-engine site mount {workspace}/<site> {conn['name']} --at /data")
        handle(_run)

    @storage_app.command("show")
    def storage_show(ref: str = typer.Argument(..., help="tenant/workspace/name or storage UUID")):
        """Show a connection, its last check and which sites mount it."""
        def _run():
            _print_conn(storage_ref(get_client(), ref))
        handle(_run)

    @storage_app.command("update")
    def storage_update(
        ref: str = typer.Argument(..., help="tenant/workspace/name or storage UUID"),
        path: Optional[str] = typer.Option(None, "--path"),
        bucket: Optional[str] = typer.Option(None, "--bucket"),
        prefix: Optional[str] = typer.Option(None, "--prefix"),
        provider: Optional[str] = typer.Option(None, "--provider"),
        endpoint: Optional[str] = typer.Option(None, "--endpoint"),
        region: Optional[str] = typer.Option(None, "--region"),
        access_key_id: Optional[str] = typer.Option(None, "--access-key-id", help="New access key (with --secret-access-key)"),
        secret_access_key: Optional[str] = typer.Option(None, "--secret-access-key", help="'-' reads stdin"),
        key_file: Optional[Path] = typer.Option(None, "--key-file", help="New service-account key"),
        project_number: Optional[str] = typer.Option(None, "--project-number"),
        host_credentials: bool = typer.Option(False, "--host-credentials", help="Forget stored keys; use the engine host's identity"),
        cache_mode: Optional[str] = typer.Option(None, "--cache-mode"),
        description: Optional[str] = typer.Option(None, "--description", "-d"),
        check: bool = typer.Option(True, "--check/--no-check"),
    ):
        """Change a connection's settings or credentials. Sites pick it up on their next restart."""
        def _run():
            c = get_client()
            conn = storage_ref(c, ref)
            secret = secret_access_key
            if access_key_id and not secret:
                secret = _read_secret(None, "AWS_SECRET_ACCESS_KEY", "Secret access key")
            body = connection_body(conn["kind"], path=path, bucket=bucket, prefix=prefix, provider=provider,
                                   endpoint=endpoint, region=region, cache_mode=cache_mode,
                                   project_number=project_number, access_key_id=access_key_id,
                                   secret_access_key=secret,
                                   service_account_json=key_file.read_text() if key_file else None,
                                   host_credentials=host_credentials)
            body["check"] = check
            if description is not None:
                body["description"] = description
            res = c.update_storage(conn["id"], body)
            if not is_json_mode():
                print_success(f"Updated '{res['name']}'")
            _print_conn(res)
            if res["mounts"] and not is_json_mode():
                err_console.print("Restart the sites that use it to apply: "
                                  + ", ".join(sorted({m['site'] for m in res['mounts']})))
        handle(_run)

    @storage_app.command("check")
    def storage_check(ref: str = typer.Argument(..., help="tenant/workspace/name or storage UUID")):
        """Test that the engine can reach the storage with its credentials."""
        def _run():
            c = get_client()
            conn = storage_ref(c, ref)
            res = c.check_storage(conn["id"])
            if is_json_mode():
                print_json(res)
            elif res["ok"]:
                print_success(res["message"])
            else:
                err_console.print(f"[red]Failed:[/red] {res['message']}")
            if not res["ok"]:
                raise typer.Exit(1)
        handle(_run)

    @storage_app.command("remove")
    def storage_remove(
        ref: str = typer.Argument(..., help="tenant/workspace/name or storage UUID"),
        delete_data: bool = typer.Option(False, "--delete-data", help="volume: also delete the Docker volume and its files"),
        yes: bool = typer.Option(False, "--yes", "-y"),
    ):
        """Remove a connection no site mounts. Buckets and host folders are never touched."""
        def _run():
            c = get_client()
            conn = storage_ref(c, ref)
            if delete_data and not yes and sys.stdin.isatty():
                if not typer.confirm(f"Delete the volume behind '{conn['name']}' and ALL its files?", default=False):
                    raise typer.Exit(1)
            res = c.delete_storage(conn["id"], delete_data=delete_data)
            if is_json_mode():
                print_json(res)
            else:
                print_success(f"Removed '{res['name']}'" + (" and its data" if res["data_deleted"] else ""))
        handle(_run)

    # ── Site mounts ──────────────────────────────────────────

    @site_app.command("mounts")
    def site_mounts(path: str = typer.Argument(..., help="tenant/workspace/site or site UUID")):
        """List the storage mounted on a site and the env vars the app gets."""
        def _run():
            c = get_client()
            site = agent_ops.site_ref(c, path)
            mounts = c.list_mounts(site["id"])
            if is_json_mode():
                print_json(mounts)
                return
            rows = [{"target": m["mount_path"] or f"{m['env_prefix']}_*", "storage": m["storage"]["name"],
                     "kind": m["storage"]["kind"], "mode": "folder" if m["mode"] == "mount" else "env vars",
                     "opts": ", ".join(x for x in (m["sub_path"] and f"sub {m['sub_path']}",
                                                   m["read_only"] and "read-only") if x),
                     "applied": "yes" if m["applied"] else "on next restart"}
                    for m in mounts]
            print_table([("target", "Path / prefix"), ("storage", "Storage"), ("kind", "Kind"), ("mode", "Mode"),
                         ("opts", "Options"), ("applied", "Applied")], rows, title=f"Storage — {path}")
        handle(_run)

    @site_app.command("mount")
    def site_mount(
        path: str = typer.Argument(..., help="tenant/workspace/site or site UUID"),
        storage: str = typer.Argument(..., help="Storage name (in the site's workspace) or UUID"),
        at: Optional[str] = typer.Option(None, "--at", help="Path in the container, e.g. /app/data (default /mnt/<name>)"),
        env: bool = typer.Option(False, "--env", help="Buckets: give the app credentials as env vars instead of a folder"),
        sub_path: str = typer.Option("", "--sub-path", "-s", help="Only this folder of the storage"),
        read_only: bool = typer.Option(False, "--read-only", "--ro"),
        prefix: Optional[str] = typer.Option(None, "--env-prefix", help="Env var prefix (default STORAGE_<NAME>)"),
        standard_env: bool = typer.Option(True, "--standard-env/--no-standard-env", help="--env: also set AWS_* / GOOGLE_APPLICATION_CREDENTIALS"),
        restart: bool = typer.Option(False, "--restart", help="Restart the site now to apply"),
    ):
        """Mount storage on a site.

        Examples:
          adhara-engine site mount acme/prod/api data --at /app/data --sub-path api --restart
          adhara-engine site mount acme/prod/api media --env --restart     # AWS_* env vars
        """
        def _run():
            c = get_client()
            site = agent_ops.site_ref(c, path)
            body = {"storage": storage, "mode": "env" if env else "mount", "sub_path": sub_path,
                    "read_only": read_only, "env_prefix": prefix, "standard_env": standard_env and env,
                    "restart": restart}
            if not env:
                name = storage if not agent_ops._is_uuid(storage) else c.get_storage(storage)["name"]
                body["mount_path"] = at or f"/mnt/{name}"
            if restart:
                err_console.print("[dim]Adding and restarting…[/dim]")
            m = c.add_mount(site["id"], body)
            if is_json_mode():
                print_json(m)
                return
            print_success(f"Mounted {describe_mount(m)}")
            console.print("  env: " + " ".join(m["env_vars"]))
            if "restart" in m:
                _print_restart(m["restart"])
            else:
                err_console.print(f"Applies on the next restart: adhara-engine site restart {path}")
        handle(_run)

    @site_app.command("unmount")
    def site_unmount(
        path: str = typer.Argument(..., help="tenant/workspace/site or site UUID"),
        mount: str = typer.Argument(..., help="Mount path, env prefix, storage name or mount id"),
        restart: bool = typer.Option(False, "--restart", help="Restart the site now to apply"),
    ):
        """Remove storage from a site (its data is kept)."""
        def _run():
            c = get_client()
            site = agent_ops.site_ref(c, path)
            m = find_mount(c.list_mounts(site["id"]), mount)
            res = c.remove_mount(site["id"], m["id"], restart=restart)
            if is_json_mode():
                print_json(res)
                return
            print_success(f"Removed {describe_mount(m)}")
            if "restart" in res:
                _print_restart(res["restart"])
            else:
                err_console.print(f"Applies on the next restart: adhara-engine site restart {path}")
        handle(_run)
