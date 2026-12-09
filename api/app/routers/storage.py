"""
Storage API — connections (where data lives) and site mounts (where a site sees it).

  GET  /api/v1/storage/capabilities                 kinds, S3 providers, bucket-mount plugin, host roots
  GET  /api/v1/workspaces/{id}/storage              connections usable in a workspace (own + tenant-wide)
  POST /api/v1/workspaces/{id}/storage              add one to the workspace
  GET  /api/v1/tenants/{id}/storage                 tenant-wide connections
  POST /api/v1/tenants/{id}/storage                 add a tenant-wide one (every workspace can mount it)
  GET/PATCH/DELETE /api/v1/storage/{id}             one connection (credentials are never returned)
  POST /api/v1/storage/{id}/check                   try it from the engine

  GET    /api/v1/sites/{id}/mounts                  a site's mounts
  POST   /api/v1/sites/{id}/mounts                  attach storage ({"restart": true} applies it now)
  DELETE /api/v1/sites/{id}/mounts/{mount_id}       detach (data is kept)
"""

import asyncio
import uuid

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.auth import require_auth
from app.core.authorize import authorize
from app.core.config import settings
from app.core.database import get_db
from app.core.permissions import Permission
from app.models.deployment import Deployment
from app.models.site import Site
from app.models.storage import SiteMount, StorageConnection
from app.models.tenant import Tenant
from app.models.workspace import Workspace
from app.services import container_manager, storage

router = APIRouter(tags=["storage"])


# ── Schemas ──────────────────────────────────────────────────


class ConnectionCreate(BaseModel):
    name: str = Field(..., description="Slug, unique in its workspace (or tenant), e.g. 'uploads'")
    kind: str = Field(..., description="volume | host_path | s3 | gcs")
    description: str | None = None
    config: dict = Field(default_factory=dict,
                         description="s3: bucket, prefix, region, endpoint, provider, cache_mode; "
                                     "gcs: bucket, prefix, project_number, cache_mode; host_path: path")
    credentials: dict | None = Field(None, description="s3: access_key_id, secret_access_key; "
                                                       "gcs: service_account_json. Omit to use host credentials.")
    check: bool = True


class ConnectionUpdate(BaseModel):
    description: str | None = None
    config: dict | None = Field(None, description="Settings to change; merged into the current config")
    credentials: dict | None = Field(None, description="Replaces the stored credentials; {} removes them")
    check: bool = True


class MountCreate(BaseModel):
    storage: str = Field(..., description="Connection id or name")
    mode: str = "mount"
    mount_path: str | None = Field(None, description="Absolute path in the container (mode 'mount')")
    sub_path: str = ""
    read_only: bool = False
    env_prefix: str | None = None
    standard_env: bool = False
    restart: bool = False


# ── Helpers ──────────────────────────────────────────────────


def _scope_check(user: dict, db: Session, conn: StorageConnection, *, write: bool):
    if conn.workspace_id:
        perm = Permission.WORKSPACE_UPDATE if write else Permission.WORKSPACE_VIEW
        return authorize(user, perm, "workspace", conn.workspace_id, db)
    perm = Permission.TENANT_UPDATE if write else Permission.TENANT_VIEW
    return authorize(user, perm, "tenant", conn.tenant_id, db)


def _get_conn(db: Session, storage_id: uuid.UUID) -> StorageConnection:
    conn = db.get(StorageConnection, storage_id)
    if not conn:
        raise HTTPException(status_code=404, detail="Storage connection not found")
    return conn


def _mounts_of(db: Session, conn: StorageConnection) -> list[dict]:
    rows = (db.query(SiteMount, Site).join(Site, Site.id == SiteMount.site_id)
            .filter(SiteMount.storage_id == conn.id).all())
    return [{"site_id": str(s.id), "site": s.slug, "mount_id": str(m.id), "mode": m.mode,
             "mount_path": m.mount_path if m.mode == "mount" else None,
             "env_prefix": m.env_prefix} for m, s in rows]


def _out(db: Session, conn: StorageConnection, *, inherited: bool = False) -> dict:
    return {
        "id": str(conn.id),
        "name": conn.name,
        "kind": conn.kind,
        "scope": "workspace" if conn.workspace_id else "tenant",
        "inherited": inherited,
        "tenant_id": str(conn.tenant_id),
        "workspace_id": str(conn.workspace_id) if conn.workspace_id else None,
        "description": conn.description,
        "location": storage.describe_location(conn),
        "config": conn.config or {},
        "has_credentials": bool(conn.secret_encrypted),
        "credentials_hint": storage.credential_hint(conn),
        "last_check": {
            "at": conn.last_check_at.isoformat() if conn.last_check_at else None,
            "ok": conn.last_check_ok,
            "message": conn.last_check_message,
        },
        "mounts": _mounts_of(db, conn),
        "created_by": conn.created_by,
        "created_at": conn.created_at.isoformat() if conn.created_at else None,
        "updated_at": conn.updated_at.isoformat() if conn.updated_at else None,
    }


async def _create(db: Session, user: dict, body: ConnectionCreate, *, tenant_id, workspace_id) -> dict:
    if body.kind == "host_path":
        # Host folders reach outside the container sandbox: platform admins only.
        await authorize(user, Permission.PLATFORM_SETTINGS, "platform", None, db)
    try:
        cfg, secret = storage.validate_connection(body.kind, body.name, body.config, body.credentials)
    except storage.StorageError as e:
        raise HTTPException(status_code=422, detail=str(e))
    conn = StorageConnection(
        tenant_id=tenant_id, workspace_id=workspace_id, name=body.name, kind=body.kind,
        description=(body.description or None), config=cfg, secret_encrypted=storage.seal(secret),
        created_by=user.get("sub") or user.get("email"),
    )
    db.add(conn)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail=f"A storage connection named '{body.name}' already exists here")
    db.refresh(conn)
    if body.check:
        await asyncio.to_thread(storage.record_check, db, conn)
    return _out(db, conn)


# ── Capabilities ─────────────────────────────────────────────


@router.get("/api/v1/storage/capabilities")
async def capabilities(user: dict = Depends(require_auth)):
    """What this engine can mount: kinds, S3 providers, whether bucket mounts work
    (rclone volume plugin) and which host folders are allowed."""
    plugin = await asyncio.to_thread(storage.plugin_status)
    roots = storage._host_roots()
    return {
        "kinds": {
            "volume": {"available": True, "modes": ["mount"]},
            "host_path": {"available": bool(roots), "modes": ["mount"], "roots": roots,
                          "admin_only": True},
            "s3": {"available": True, "modes": ["mount", "env"] if plugin.get("enabled") else ["env"],
                   "providers": list(storage.S3_PROVIDERS)},
            "gcs": {"available": True, "modes": ["mount", "env"] if plugin.get("enabled") else ["env"]},
        },
        "bucket_mounts": plugin,
        "plugin_install": "scripts/install-storage-plugin.sh",
        "cache_modes": list(storage.CACHE_MODES),
        "host_roots_setting": "STORAGE_HOST_ROOTS",
        "plugin_alias": settings.storage_rclone_plugin,
    }


# ── Workspace / tenant scope ─────────────────────────────────


@router.get("/api/v1/workspaces/{workspace_id}/storage")
async def list_workspace_storage(workspace_id: uuid.UUID, db: Session = Depends(get_db),
                                 user: dict = Depends(require_auth)):
    await authorize(user, Permission.WORKSPACE_VIEW, "workspace", workspace_id, db)
    ws = db.get(Workspace, workspace_id)
    if not ws:
        raise HTTPException(status_code=404, detail="Workspace not found")
    rows = (db.query(StorageConnection)
            .filter(StorageConnection.tenant_id == ws.tenant_id)
            .filter((StorageConnection.workspace_id == ws.id) | StorageConnection.workspace_id.is_(None))
            .order_by(StorageConnection.workspace_id.is_(None), StorageConnection.name).all())
    return [_out(db, c, inherited=c.workspace_id is None) for c in rows]


@router.post("/api/v1/workspaces/{workspace_id}/storage", status_code=201)
async def create_workspace_storage(workspace_id: uuid.UUID, body: ConnectionCreate,
                                   db: Session = Depends(get_db), user: dict = Depends(require_auth)):
    await authorize(user, Permission.WORKSPACE_UPDATE, "workspace", workspace_id, db)
    ws = db.get(Workspace, workspace_id)
    if not ws:
        raise HTTPException(status_code=404, detail="Workspace not found")
    return await _create(db, user, body, tenant_id=ws.tenant_id, workspace_id=ws.id)


@router.get("/api/v1/tenants/{tenant_id}/storage")
async def list_tenant_storage(tenant_id: uuid.UUID, db: Session = Depends(get_db),
                              user: dict = Depends(require_auth)):
    await authorize(user, Permission.TENANT_VIEW, "tenant", tenant_id, db)
    rows = (db.query(StorageConnection)
            .filter(StorageConnection.tenant_id == tenant_id, StorageConnection.workspace_id.is_(None))
            .order_by(StorageConnection.name).all())
    return [_out(db, c) for c in rows]


@router.post("/api/v1/tenants/{tenant_id}/storage", status_code=201)
async def create_tenant_storage(tenant_id: uuid.UUID, body: ConnectionCreate,
                                db: Session = Depends(get_db), user: dict = Depends(require_auth)):
    await authorize(user, Permission.TENANT_UPDATE, "tenant", tenant_id, db)
    if not db.get(Tenant, tenant_id):
        raise HTTPException(status_code=404, detail="Tenant not found")
    return await _create(db, user, body, tenant_id=tenant_id, workspace_id=None)


# ── One connection ───────────────────────────────────────────


@router.get("/api/v1/storage/{storage_id}")
async def get_storage(storage_id: uuid.UUID, db: Session = Depends(get_db), user: dict = Depends(require_auth)):
    conn = _get_conn(db, storage_id)
    await _scope_check(user, db, conn, write=False)
    return _out(db, conn)


@router.patch("/api/v1/storage/{storage_id}")
async def update_storage(storage_id: uuid.UUID, body: ConnectionUpdate, db: Session = Depends(get_db),
                         user: dict = Depends(require_auth)):
    """Change settings or credentials. Sites using it pick the change up on their next
    deploy or restart."""
    conn = _get_conn(db, storage_id)
    await _scope_check(user, db, conn, write=True)
    if conn.kind == "host_path" and body.config is not None:
        await authorize(user, Permission.PLATFORM_SETTINGS, "platform", None, db)
    existing = storage.unseal(conn)
    try:
        if body.credentials is not None and body.credentials == {}:
            existing = None  # explicit removal: fall back to host credentials
        cfg, secret = storage.validate_connection(
            conn.kind, conn.name, {**(conn.config or {}), **(body.config or {})},
            body.credentials or None, existing_secret=existing,
        )
    except storage.StorageError as e:
        raise HTTPException(status_code=422, detail=str(e))
    conn.config = cfg
    conn.secret_encrypted = storage.seal(secret)
    if body.description is not None:
        conn.description = body.description or None
    db.commit()
    db.refresh(conn)
    if body.check:
        await asyncio.to_thread(storage.record_check, db, conn)
    return _out(db, conn)


@router.delete("/api/v1/storage/{storage_id}")
async def delete_storage(storage_id: uuid.UUID, delete_data: bool = False, db: Session = Depends(get_db),
                         user: dict = Depends(require_auth)):
    """Remove a connection that no site mounts. Buckets and host folders are never
    touched; for a volume, delete_data=true also deletes the Docker volume and its data."""
    conn = _get_conn(db, storage_id)
    await _scope_check(user, db, conn, write=True)
    mounts = _mounts_of(db, conn)
    if mounts:
        sites = ", ".join(sorted({m["site"] for m in mounts}))
        raise HTTPException(status_code=409, detail=f"Still mounted by: {sites}. Remove those mounts first.")
    data_deleted = False
    if delete_data and conn.kind == "volume":
        try:
            data_deleted = await asyncio.to_thread(storage.remove_volume, conn)
        except Exception as e:
            raise HTTPException(status_code=409, detail=f"Could not delete the volume: {e}")
    db.delete(conn)
    db.commit()
    return {"status": "deleted", "name": conn.name, "data_deleted": data_deleted}


@router.post("/api/v1/storage/{storage_id}/check")
async def check_storage(storage_id: uuid.UUID, db: Session = Depends(get_db), user: dict = Depends(require_auth)):
    conn = _get_conn(db, storage_id)
    await _scope_check(user, db, conn, write=False)
    ok, message = await asyncio.to_thread(storage.record_check, db, conn)
    return {"ok": ok, "message": message}


# ── Site mounts ──────────────────────────────────────────────


def _site(db: Session, site_id: uuid.UUID) -> Site:
    site = db.get(Site, site_id)
    if not site:
        raise HTTPException(status_code=404, detail="Site not found")
    return site


def _resolve_storage(db: Session, site: Site, ref: str) -> StorageConnection:
    q = db.query(StorageConnection).filter(StorageConnection.tenant_id == site.tenant_id).filter(
        (StorageConnection.workspace_id == site.workspace_id) | StorageConnection.workspace_id.is_(None))
    try:
        conn = q.filter(StorageConnection.id == uuid.UUID(ref)).first()
    except ValueError:
        # by name: the workspace's own wins over a tenant-wide one
        conn = q.filter(StorageConnection.name == ref).order_by(StorageConnection.workspace_id.is_(None)).first()
    if not conn:
        raise HTTPException(status_code=404, detail=f"No storage connection '{ref}' in this site's workspace")
    return conn


def _mount_out(m: SiteMount, applied_at) -> dict:
    conn = m.storage
    changed = max(t for t in (m.created_at, conn.updated_at) if t) if (m.created_at or conn.updated_at) else None
    return {
        "id": str(m.id),
        "storage": {"id": str(conn.id), "name": conn.name, "kind": conn.kind,
                    "location": storage.describe_location(conn),
                    "scope": "workspace" if conn.workspace_id else "tenant"},
        "mode": m.mode,
        "mount_path": m.mount_path if m.mode == "mount" else None,
        "sub_path": m.sub_path,
        "read_only": m.read_only,
        "env_prefix": m.env_prefix,
        "standard_env": m.standard_env,
        "env_vars": _env_names(m),
        "applied": bool(applied_at and changed and applied_at >= changed),
        "created_at": m.created_at.isoformat() if m.created_at else None,
    }


def _env_names(m: SiteMount) -> list[str]:
    p = m.env_prefix or ""
    if m.mode == "mount":
        return [f"{p}_PATH"]
    names = [f"{p}_BUCKET", f"{p}_PREFIX"]
    if m.storage.kind == "s3":
        names += [f"{p}_PROVIDER", f"{p}_REGION", f"{p}_ENDPOINT", f"{p}_ACCESS_KEY_ID", f"{p}_SECRET_ACCESS_KEY"]
        if m.standard_env:
            names += ["AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_REGION", "AWS_DEFAULT_REGION",
                      "AWS_ENDPOINT_URL_S3"]
    else:
        names += [f"{p}_CREDENTIALS_FILE"]
        if m.standard_env:
            names += ["GOOGLE_APPLICATION_CREDENTIALS"]
    return names


def _applied_at(db: Session, site: Site):
    d = db.get(Deployment, site.current_deployment_id) if site.current_deployment_id else None
    return d.deployed_at if d else None


async def _restart(db: Session, site: Site) -> dict:
    if not site.current_deployment_id:
        return {"restarted": False, "message": "The site hasn't been deployed yet; mounts apply on its first deploy"}
    d = await container_manager.restart_site(db, str(site.id))
    if d.status == "failed":
        return {"restarted": False, "version": d.version,
                "message": f"Restart failed: {d.deploy_logs or 'the new container did not start'}"}
    return {"restarted": True, "version": d.version, "message": f"Restarted as v{d.version}"}


@router.get("/api/v1/sites/{site_id}/mounts")
async def list_mounts(site_id: uuid.UUID, db: Session = Depends(get_db), user: dict = Depends(require_auth)):
    await authorize(user, Permission.SITE_VIEW, "site", site_id, db)
    site = _site(db, site_id)
    applied = _applied_at(db, site)
    return [_mount_out(m, applied) for m in storage.site_mounts(db, site.id)]


@router.post("/api/v1/sites/{site_id}/mounts", status_code=201)
async def add_mount(site_id: uuid.UUID, body: MountCreate, db: Session = Depends(get_db),
                    user: dict = Depends(require_auth)):
    """Attach storage to a site. It takes effect on the next deploy or restart
    (restart=true restarts now; the restart is health-checked)."""
    await authorize(user, Permission.SITE_UPDATE, "site", site_id, db)
    site = _site(db, site_id)
    conn = _resolve_storage(db, site, body.storage)
    try:
        fields = storage.validate_mount(conn, mode=body.mode, mount_path=body.mount_path,
                                        sub_path=body.sub_path, env_prefix=body.env_prefix)
    except storage.StorageError as e:
        raise HTTPException(status_code=422, detail=str(e))
    if body.mode == "mount" and conn.kind in storage.BUCKET_KINDS:
        plugin = await asyncio.to_thread(storage.plugin_status)
        if not plugin.get("enabled"):
            raise HTTPException(status_code=422, detail=(
                "Mounting buckets as folders needs the rclone volume plugin on the engine host "
                "(scripts/install-storage-plugin.sh). Use mode 'env' to give the app the bucket's "
                "credentials instead."))
    m = SiteMount(site_id=site.id, storage_id=conn.id, read_only=body.read_only,
                  standard_env=body.standard_env and body.mode == "env",
                  created_by=user.get("sub") or user.get("email"), **fields)
    db.add(m)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        what = "env prefix" if body.mode == "env" else "path"
        raise HTTPException(status_code=409, detail=f"This site already has a mount at that {what}")
    db.refresh(m)
    out = _mount_out(m, _applied_at(db, site))
    if body.restart:
        await authorize(user, Permission.SITE_RESTART, "site", site_id, db)
        out["restart"] = await _restart(db, site)
        db.refresh(m)
        out["applied"] = _mount_out(m, _applied_at(db, site))["applied"]
    return out


@router.delete("/api/v1/sites/{site_id}/mounts/{mount_id}")
async def remove_mount(site_id: uuid.UUID, mount_id: uuid.UUID, restart: bool = False,
                       db: Session = Depends(get_db), user: dict = Depends(require_auth)):
    """Detach storage from a site; its data is kept. Applies on the next deploy or restart."""
    await authorize(user, Permission.SITE_UPDATE, "site", site_id, db)
    site = _site(db, site_id)
    m = db.query(SiteMount).filter(SiteMount.id == mount_id, SiteMount.site_id == site_id).first()
    if not m:
        raise HTTPException(status_code=404, detail="Mount not found")
    db.delete(m)
    db.commit()
    out: dict = {"status": "removed"}
    if restart:
        await authorize(user, Permission.SITE_RESTART, "site", site_id, db)
        out["restart"] = await _restart(db, site)
    return out
