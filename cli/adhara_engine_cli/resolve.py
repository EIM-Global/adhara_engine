"""Resolve slug paths (tenant/workspace/site) to records.

Uses the engine's /api/v1/resolve endpoint, which checks permission on the
resolved resource itself, so tokens scoped to one workspace or site can still
use slug paths. Falls back to listing (older engines without the endpoint).
"""

from adhara_engine_cli.client import EngineAPIError, EngineClient


def _lookup(client: EngineClient, path: str, key: str) -> str | None:
    """ID for `key` via /resolve; None when the engine lacks the endpoint."""
    try:
        ids = client.resolve_path(path)
    except EngineAPIError as e:
        if e.status_code == 404 and f"'{path}'" in str(e.detail):
            raise ValueError(f"'{path}' not found (or not visible to this token)") from e
        if e.status_code in (404, 405):
            return None
        raise
    return ids.get(key)


def resolve_tenant(client: EngineClient, slug: str) -> dict:
    """Find tenant by slug. Returns tenant dict or raises."""
    tid = _lookup(client, slug, "tenant_id")
    if tid:
        return client.get_tenant(tid)
    for t in client.list_tenants():
        if t["slug"] == slug:
            return t
    raise ValueError(f"Tenant '{slug}' not found")


def resolve_workspace(client: EngineClient, path: str) -> dict:
    """Resolve 'tenant-slug/workspace-slug' to workspace dict."""
    parts = path.split("/")
    if len(parts) != 2:
        raise ValueError(f"Expected 'tenant/workspace', got '{path}'")
    wid = _lookup(client, path, "workspace_id")
    if wid:
        return client.get_workspace(wid)
    tenant_slug, ws_slug = parts
    tenant = resolve_tenant(client, tenant_slug)
    for w in client.list_workspaces(tenant["id"]):
        if w["slug"] == ws_slug:
            return w
    raise ValueError(f"Workspace '{ws_slug}' not found in tenant '{tenant_slug}'")


def resolve_site(client: EngineClient, path: str) -> dict:
    """Resolve 'tenant/workspace/site' to site dict."""
    parts = path.split("/")
    if len(parts) != 3:
        raise ValueError(f"Expected 'tenant/workspace/site', got '{path}'")
    sid = _lookup(client, path, "site_id")
    if sid:
        return client.get_site(sid)
    tenant_slug, ws_slug, site_slug = parts
    workspace = resolve_workspace(client, f"{tenant_slug}/{ws_slug}")
    for s in client.list_sites(workspace["id"]):
        if s["slug"] == site_slug:
            return s
    raise ValueError(f"Site '{site_slug}' not found in workspace '{ws_slug}'")
