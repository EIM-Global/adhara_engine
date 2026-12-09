"""
Release retention API — the cleanup policy for old release images.

  GET  /api/v1/platform/retention          platform policy + defaults + limits
  PUT  /api/v1/platform/retention          change it (platform admins)
  POST /api/v1/platform/retention/run      clean up every site now (dry_run to preview)
  GET  /api/v1/sites/{id}/retention        a site's effective policy and what it keeps / cleans
  PUT  /api/v1/sites/{id}/retention        set the site's overrides ({"override": null} = inherit)
  POST /api/v1/sites/{id}/retention/run    clean up this site now (dry_run to preview)
  POST /api/v1/sites/{id}/releases/{version}/pin   pin / unpin a release
"""

import asyncio
import uuid

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.core.auth import require_auth
from app.core.authorize import authorize
from app.core.database import get_db
from app.core.permissions import Permission
from app.models.deployment import Deployment
from app.models.site import Site
from app.services import retention

router = APIRouter(tags=["retention"])


def _policy_info(policy: dict, sources: dict | None = None) -> dict:
    return {
        "policy": policy,
        "sources": sources,
        "defaults": retention.DEFAULTS,
        "limits": {k: {"min": lo, "max": hi} for k, (lo, hi) in retention.LIMITS.items()},
    }


def _site(db: Session, site_id: uuid.UUID) -> Site:
    site = db.get(Site, site_id)
    if not site:
        raise HTTPException(status_code=404, detail="Site not found")
    return site


class PolicyUpdate(BaseModel):
    policy: dict
    replace: bool = False  # true: unset keys fall back to the defaults


class SiteOverride(BaseModel):
    override: dict | None = None  # null = use the platform policy
    replace: bool = True


class RunRequest(BaseModel):
    dry_run: bool = False


class PinRequest(BaseModel):
    pinned: bool = True


@router.get("/api/v1/platform/retention")
async def get_platform_retention(db: Session = Depends(get_db), user: dict = Depends(require_auth)):
    await authorize(user, Permission.PLATFORM_DASHBOARD, "platform", None, db)
    overrides = retention.platform_overrides(db)
    policy = {**retention.DEFAULTS, **overrides}
    return _policy_info(policy, {k: "platform" if k in overrides else "default" for k in policy})


@router.put("/api/v1/platform/retention")
async def set_platform_retention(
    data: PolicyUpdate, db: Session = Depends(get_db), user: dict = Depends(require_auth)
):
    await authorize(user, Permission.PLATFORM_SETTINGS, "platform", None, db)
    try:
        policy = retention.save_platform_policy(db, data.policy, replace=data.replace)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    overrides = retention.platform_overrides(db)
    return _policy_info(policy, {k: "platform" if k in overrides else "default" for k in policy})


@router.post("/api/v1/platform/retention/run")
async def run_platform_retention(
    data: RunRequest, db: Session = Depends(get_db), user: dict = Depends(require_auth)
):
    await authorize(user, Permission.PLATFORM_SETTINGS, "platform", None, db)
    return await asyncio.to_thread(retention.apply_all, db, dry_run=data.dry_run)


@router.get("/api/v1/sites/{site_id}/retention")
async def get_site_retention(
    site_id: uuid.UUID, db: Session = Depends(get_db), user: dict = Depends(require_auth)
):
    """The site's effective policy (and where each value comes from) and, for
    every release, whether it is kept and why."""
    await authorize(user, Permission.SITE_VIEW, "site", site_id, db)
    site = _site(db, site_id)
    policy, sources = retention.effective_policy(db, site)
    _, decisions = retention.site_plan(db, site)
    rows = retention.describe(decisions)
    return {
        **_policy_info(policy, sources),
        "override": site.retention_policy or None,
        "releases": rows,
        "summary": {
            "kept": sum(1 for r in rows if r["keep"]),
            "to_clean": sum(1 for r in rows if r["will_clean"]),
            "cleaned": sum(1 for d in decisions if d.release.pruned_at is not None),
            "pinned": sum(1 for d in decisions if d.release.pinned),
        },
    }


@router.put("/api/v1/sites/{site_id}/retention")
async def set_site_retention(
    site_id: uuid.UUID, data: SiteOverride, db: Session = Depends(get_db),
    user: dict = Depends(require_auth),
):
    await authorize(user, Permission.SITE_UPDATE, "site", site_id, db)
    site = _site(db, site_id)
    try:
        if data.override is None:
            site.retention_policy = None
        else:
            cleaned = retention.validate(data.override)
            base = {} if data.replace else retention.site_overrides(site)
            site.retention_policy = {**base, **cleaned} or None
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    db.commit()
    return await get_site_retention(site_id, db, user)


@router.post("/api/v1/sites/{site_id}/retention/run")
async def run_site_retention(
    site_id: uuid.UUID, data: RunRequest, db: Session = Depends(get_db),
    user: dict = Depends(require_auth),
):
    await authorize(user, Permission.SITE_UPDATE, "site", site_id, db)
    site = _site(db, site_id)
    return await asyncio.to_thread(retention.apply_site, db, site, dry_run=data.dry_run)


@router.post("/api/v1/sites/{site_id}/releases/{version}/pin")
async def pin_release(
    site_id: uuid.UUID, version: int, data: PinRequest, db: Session = Depends(get_db),
    user: dict = Depends(require_auth),
):
    """Pinned releases are never cleaned up, so they can always be rolled back to."""
    await authorize(user, Permission.SITE_DEPLOY, "site", site_id, db)
    _site(db, site_id)
    d = db.query(Deployment).filter(Deployment.site_id == site_id, Deployment.version == version).first()
    if not d:
        raise HTTPException(status_code=404, detail=f"No release v{version}")
    if data.pinned and d.pruned_at is not None:
        raise HTTPException(status_code=409, detail=f"v{version} was already cleaned up by the retention policy")
    if data.pinned and d.status == "failed":
        raise HTTPException(status_code=409, detail=f"v{version} failed; only releases that ran can be pinned")
    d.pinned = data.pinned
    db.commit()
    return {"version": d.version, "pinned": d.pinned}
