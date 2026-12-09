"""Registry logins used to pull private images (sites, rollbacks, jobs).

    PUT    /api/v1/workspaces/{id}/registry-credentials        add/replace (workspace only)
    GET    /api/v1/workspaces/{id}/registry-credentials        list (incl. inherited tenant-wide)
    DELETE /api/v1/workspaces/{id}/registry-credentials/{host}
    PUT    /api/v1/tenants/{id}/registry-credentials           add/replace (all workspaces)
    GET    /api/v1/tenants/{id}/registry-credentials
    DELETE /api/v1/tenants/{id}/registry-credentials/{host}

Passwords/tokens are encrypted at rest and never returned.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime

import docker
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.auth import require_auth
from app.core.authorize import authorize
from app.core.database import get_db
from app.core.encryption import encrypt_value
from app.core.permissions import Permission
from app.models.registry_credential import RegistryCredential
from app.models.tenant import Tenant
from app.models.workspace import Workspace
from app.services import registry_auth

router = APIRouter(tags=["registry-credentials"])


class RegistryCredentialSet(BaseModel):
    registry: str = Field(..., description="Registry host: docker.io, ghcr.io, 123.dkr.ecr.us-east-1.amazonaws.com, ...")
    username: str = Field(..., min_length=1, max_length=255,
                          description="Username (GCP JSON key: _json_key; ECR: AWS)")
    password: str = Field(..., min_length=1, max_length=65536, description="Password or access token")
    verify: bool = Field(True, description="Log in to the registry first and reject bad credentials")


class RegistryCredentialOut(BaseModel):
    id: uuid.UUID
    registry: str
    username: str
    scope: str  # "workspace" | "tenant"
    workspace_id: uuid.UUID | None
    created_by: str | None
    created_at: datetime | None
    updated_at: datetime | None


def _out(c: RegistryCredential) -> RegistryCredentialOut:
    return RegistryCredentialOut(
        id=c.id, registry=c.registry, username=c.username,
        scope="workspace" if c.workspace_id else "tenant", workspace_id=c.workspace_id,
        created_by=c.created_by, created_at=c.created_at, updated_at=c.updated_at,
    )


def _normalize(host: str) -> str:
    try:
        return registry_auth.normalize_registry(host)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))


async def _upsert(db: Session, body: RegistryCredentialSet, user: dict, *,
                  tenant_id: uuid.UUID, workspace_id: uuid.UUID | None) -> RegistryCredentialOut:
    registry = _normalize(body.registry)
    if body.verify:
        try:
            await asyncio.to_thread(
                registry_auth.verify_login, docker.from_env(), registry, body.username, body.password
            )
        except registry_auth.RegistryError as e:
            raise HTTPException(status_code=422, detail=f"{e} (send verify=false to store anyway)")
    q = db.query(RegistryCredential).filter(
        RegistryCredential.tenant_id == tenant_id, RegistryCredential.registry == registry
    )
    q = (q.filter(RegistryCredential.workspace_id == workspace_id) if workspace_id
         else q.filter(RegistryCredential.workspace_id.is_(None)))
    cred = q.first()
    if cred is None:
        cred = RegistryCredential(tenant_id=tenant_id, workspace_id=workspace_id, registry=registry)
        db.add(cred)
    cred.username = body.username
    cred.password_encrypted = encrypt_value(body.password)
    cred.created_by = cred.created_by or user.get("sub")
    db.commit()
    db.refresh(cred)
    return _out(cred)


def _delete(db: Session, *, tenant_id, workspace_id, registry: str) -> dict:
    registry = _normalize(registry)
    q = db.query(RegistryCredential).filter(
        RegistryCredential.tenant_id == tenant_id, RegistryCredential.registry == registry
    )
    q = (q.filter(RegistryCredential.workspace_id == workspace_id) if workspace_id
         else q.filter(RegistryCredential.workspace_id.is_(None)))
    deleted = q.delete(synchronize_session=False)
    db.commit()
    if not deleted:
        raise HTTPException(status_code=404, detail=f"No {registry} login at this scope")
    return {"deleted": registry}


def _workspace(db: Session, workspace_id: uuid.UUID) -> Workspace:
    ws = db.get(Workspace, workspace_id)
    if not ws:
        raise HTTPException(status_code=404, detail="Workspace not found")
    return ws


def _tenant(db: Session, tenant_id: uuid.UUID) -> Tenant:
    t = db.get(Tenant, tenant_id)
    if not t:
        raise HTTPException(status_code=404, detail="Tenant not found")
    return t


# ── Workspace scope ─────────────────────────────────────────────────


@router.get("/api/v1/workspaces/{workspace_id}/registry-credentials",
            response_model=list[RegistryCredentialOut])
async def list_workspace_credentials(workspace_id: uuid.UUID, db: Session = Depends(get_db),
                                     user: dict = Depends(require_auth)):
    """Logins that apply to this workspace: its own plus tenant-wide ones it inherits."""
    await authorize(user, Permission.WORKSPACE_VIEW, "workspace", workspace_id, db)
    ws = _workspace(db, workspace_id)
    rows = (
        db.query(RegistryCredential)
        .filter(RegistryCredential.tenant_id == ws.tenant_id)
        .filter((RegistryCredential.workspace_id == ws.id) | RegistryCredential.workspace_id.is_(None))
        .order_by(RegistryCredential.registry, RegistryCredential.workspace_id.is_(None))
        .all()
    )
    return [_out(c) for c in rows]


@router.put("/api/v1/workspaces/{workspace_id}/registry-credentials",
            response_model=RegistryCredentialOut)
async def set_workspace_credential(workspace_id: uuid.UUID, body: RegistryCredentialSet,
                                   db: Session = Depends(get_db), user: dict = Depends(require_auth)):
    await authorize(user, Permission.WORKSPACE_UPDATE, "workspace", workspace_id, db)
    ws = _workspace(db, workspace_id)
    return await _upsert(db, body, user, tenant_id=ws.tenant_id, workspace_id=ws.id)


@router.delete("/api/v1/workspaces/{workspace_id}/registry-credentials/{registry}")
async def delete_workspace_credential(workspace_id: uuid.UUID, registry: str,
                                      db: Session = Depends(get_db), user: dict = Depends(require_auth)):
    await authorize(user, Permission.WORKSPACE_UPDATE, "workspace", workspace_id, db)
    ws = _workspace(db, workspace_id)
    return _delete(db, tenant_id=ws.tenant_id, workspace_id=ws.id, registry=registry)


# ── Tenant scope (shared by every workspace) ────────────────────────


@router.get("/api/v1/tenants/{tenant_id}/registry-credentials",
            response_model=list[RegistryCredentialOut])
async def list_tenant_credentials(tenant_id: uuid.UUID, db: Session = Depends(get_db),
                                  user: dict = Depends(require_auth)):
    await authorize(user, Permission.TENANT_VIEW, "tenant", tenant_id, db)
    _tenant(db, tenant_id)
    rows = (
        db.query(RegistryCredential)
        .filter(RegistryCredential.tenant_id == tenant_id, RegistryCredential.workspace_id.is_(None))
        .order_by(RegistryCredential.registry)
        .all()
    )
    return [_out(c) for c in rows]


@router.put("/api/v1/tenants/{tenant_id}/registry-credentials", response_model=RegistryCredentialOut)
async def set_tenant_credential(tenant_id: uuid.UUID, body: RegistryCredentialSet,
                                db: Session = Depends(get_db), user: dict = Depends(require_auth)):
    await authorize(user, Permission.TENANT_UPDATE, "tenant", tenant_id, db)
    _tenant(db, tenant_id)
    return await _upsert(db, body, user, tenant_id=tenant_id, workspace_id=None)


@router.delete("/api/v1/tenants/{tenant_id}/registry-credentials/{registry}")
async def delete_tenant_credential(tenant_id: uuid.UUID, registry: str,
                                   db: Session = Depends(get_db), user: dict = Depends(require_auth)):
    await authorize(user, Permission.TENANT_UPDATE, "tenant", tenant_id, db)
    return _delete(db, tenant_id=tenant_id, workspace_id=None, registry=registry)
