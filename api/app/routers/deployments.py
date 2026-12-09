"""
Deployment and pipeline endpoints.

Deploy flow:
  POST /api/v1/sites/{id}/deploy
    -> Creates PipelineRun + enqueues ARQ job
    -> Returns 202 with pipeline_run_id
    -> Worker executes: clone -> scan -> build -> push -> deploy

Rollback / exec:
  POST /api/v1/sites/{id}/rollback       — redeploy an earlier image (no rebuild)
  POST /api/v1/sites/{id}/exec           — run a command in the live container

Pipeline monitoring:
  GET /api/v1/sites/{id}/pipelines       — list pipeline runs
  GET /api/v1/pipelines/{id}             — get pipeline run with stages
  POST /api/v1/pipelines/{id}/cancel     — cancel a running pipeline

Legacy sync deploy is still available via `synchronous: true` in request body.
"""

import asyncio
import logging
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.auth import require_auth
from app.core.authorize import authorize
from app.core.database import get_db
from app.core.permissions import Permission
from app.models.deployment import Deployment
from app.models.pipeline import PipelineRun, PipelineStage
from app.models.site import Site
from app.schemas.deployment import DeploymentResponse
from app.schemas.pipeline import (
    DeployRequest,
    PipelineRunResponse,
    PipelineRunSummary,
)
from app.services import container_manager, pipeline_queue, releases, retention

router = APIRouter(tags=["deployments"])
logger = logging.getLogger(__name__)

# ── Deploy ────────────────────────────────────────────────────────────


@router.post("/api/v1/sites/{site_id}/deploy", status_code=202)
async def deploy_site(
    site_id: uuid.UUID,
    body: DeployRequest | None = None,
    db: Session = Depends(get_db),
    user: dict = Depends(require_auth),
):
    """Trigger a deployment for a site.

    Creates a PipelineRun and enqueues an ARQ job to execute the pipeline.
    Returns 202 with the pipeline_run_id for tracking.

    If `synchronous: true` is passed, falls back to legacy sync deploy.
    """
    await authorize(user, Permission.SITE_DEPLOY, "site", site_id, db)

    site = db.query(Site).filter(Site.id == site_id).first()
    if not site:
        raise HTTPException(status_code=404, detail="Site not found")

    # Legacy sync deploy path
    if body and body.synchronous:
        try:
            deployment = await container_manager.deploy_site(db, str(site_id))
            return DeploymentResponse.model_validate(deployment)
        except ValueError as e:
            raise HTTPException(status_code=404, detail=str(e))
        except Exception as e:
            raise HTTPException(status_code=500, detail=str(e))

    # Pipeline-based async deploy
    run = await pipeline_queue.start_pipeline(
        db,
        site,
        user,
        git_ref=body.git_ref if body else None,
        commit_sha=body.commit_sha if body else None,
        build_driver=body.build_driver if body else None,
    )
    return {
        "pipeline_run_id": str(run.id),
        "status": "pending",
        "message": "Pipeline enqueued. Use GET /api/v1/pipelines/{id} to track progress.",
    }


# ── Stop / Restart ───────────────────────────────────────────────────


@router.post("/api/v1/sites/{site_id}/stop", status_code=200)
async def stop_site(
    site_id: uuid.UUID,
    db: Session = Depends(get_db),
    user: dict = Depends(require_auth),
):
    """Stop a running site."""
    await authorize(user, Permission.SITE_STOP, "site", site_id, db)
    try:
        await container_manager.stop_site(db, str(site_id))
        return {"status": "stopped", "site_id": str(site_id)}
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.post("/api/v1/sites/{site_id}/restart", status_code=200)
async def restart_site(
    site_id: uuid.UUID,
    db: Session = Depends(get_db),
    user: dict = Depends(require_auth),
):
    """Restart a site's container."""
    await authorize(user, Permission.SITE_RESTART, "site", site_id, db)
    try:
        deployment = await container_manager.restart_site(db, str(site_id))
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    if deployment.status == "failed":
        site = db.get(Site, site_id)
        still_up = site is not None and site.status == "running"
        raise HTTPException(
            status_code=409,
            detail=(f"Restart failed: {deployment.deploy_logs or 'the new container did not start'}"
                    + ("" if still_up or "restored" in (deployment.deploy_logs or "")
                       else " The site is down — roll back to a previous release.")),
        )
    return {"status": "restarted", "site_id": str(site_id), "version": deployment.version}


# ── Logs / Status ────────────────────────────────────────────────────


@router.get("/api/v1/sites/{site_id}/logs")
async def get_site_logs(
    site_id: uuid.UUID,
    tail: int = 100,
    db: Session = Depends(get_db),
    user: dict = Depends(require_auth),
):
    """Get container logs for a site."""
    await authorize(user, Permission.SITE_LOGS, "site", site_id, db)
    try:
        lines = await container_manager.get_site_logs(db, str(site_id), tail=tail)
        return {"site_id": str(site_id), "lines": lines}
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.get("/api/v1/sites/{site_id}/status")
async def get_site_container_status(
    site_id: uuid.UUID,
    db: Session = Depends(get_db),
    user: dict = Depends(require_auth),
):
    """Get container status for a site."""
    await authorize(user, Permission.SITE_VIEW, "site", site_id, db)
    try:
        return await container_manager.get_site_status(db, str(site_id))
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.get(
    "/api/v1/sites/{site_id}/deployments",
    response_model=list[DeploymentResponse],
)
async def list_deployments(
    site_id: uuid.UUID,
    db: Session = Depends(get_db),
    user: dict = Depends(require_auth),
):
    """List all deployments for a site."""
    await authorize(user, Permission.SITE_VIEW, "site", site_id, db)
    return (
        db.query(Deployment)
        .filter(Deployment.site_id == site_id)
        .order_by(Deployment.version.desc())
        .all()
    )


# ── Pipeline Endpoints ───────────────────────────────────────────────


@router.get(
    "/api/v1/sites/{site_id}/pipelines",
    response_model=list[PipelineRunSummary],
)
async def list_pipelines(
    site_id: uuid.UUID,
    limit: int = 20,
    db: Session = Depends(get_db),
    user: dict = Depends(require_auth),
):
    """List pipeline runs for a site."""
    await authorize(user, Permission.SITE_VIEW, "site", site_id, db)
    return (
        db.query(PipelineRun)
        .filter(PipelineRun.site_id == site_id)
        .order_by(PipelineRun.created_at.desc())
        .limit(limit)
        .all()
    )


@router.get(
    "/api/v1/pipelines/{pipeline_run_id}",
    response_model=PipelineRunResponse,
)
async def get_pipeline(
    pipeline_run_id: uuid.UUID,
    db: Session = Depends(get_db),
    user: dict = Depends(require_auth),
):
    """Get a pipeline run with all its stages."""
    run = db.query(PipelineRun).filter(PipelineRun.id == pipeline_run_id).first()
    if not run:
        raise HTTPException(status_code=404, detail="Pipeline run not found")
    await authorize(user, Permission.SITE_VIEW, "site", run.site_id, db)
    return run


@router.post("/api/v1/pipelines/{pipeline_run_id}/cancel", status_code=200)
async def cancel_pipeline(
    pipeline_run_id: uuid.UUID,
    db: Session = Depends(get_db),
    user: dict = Depends(require_auth),
):
    """Cancel a running or pending pipeline."""
    run = db.query(PipelineRun).filter(PipelineRun.id == pipeline_run_id).first()
    if not run:
        raise HTTPException(status_code=404, detail="Pipeline run not found")

    if run.status not in ("pending", "running"):
        raise HTTPException(
            status_code=409,
            detail=f"Cannot cancel pipeline in status: {run.status}",
        )

    run.status = "cancelled"
    run.finished_at = datetime.now(timezone.utc)

    # Mark pending/running stages as skipped
    for stage in run.stages:
        if stage.status in ("pending", "running"):
            stage.status = "skipped"
            stage.finished_at = datetime.now(timezone.utc)

    db.commit()
    return {"status": "cancelled", "pipeline_run_id": str(run.id)}


@router.post("/api/v1/sites/{site_id}/pipelines/cancel-pending", status_code=200)
async def cancel_pending_pipelines(
    site_id: uuid.UUID,
    db: Session = Depends(get_db),
    user: dict = Depends(require_auth),
):
    """Cancel all pending pipeline runs for a site."""
    await authorize(user, Permission.SITE_DEPLOY, "site", site_id, db)

    pending_runs = (
        db.query(PipelineRun)
        .filter(PipelineRun.site_id == site_id, PipelineRun.status == "pending")
        .all()
    )

    now = datetime.now(timezone.utc)
    cancelled_count = 0
    for run in pending_runs:
        run.status = "cancelled"
        run.finished_at = now
        for stage in run.stages:
            if stage.status in ("pending", "running"):
                stage.status = "skipped"
                stage.finished_at = now
        cancelled_count += 1

    db.commit()
    return {"cancelled": cancelled_count, "site_id": str(site_id)}


@router.delete("/api/v1/sites/{site_id}/pipelines/completed", status_code=200)
async def clear_completed_pipelines(
    site_id: uuid.UUID,
    db: Session = Depends(get_db),
    user: dict = Depends(require_auth),
):
    """Delete all finished (cancelled/failed/success) pipeline runs for a site.

    Keeps only pending and running pipelines. Use this to clean up old history.
    """
    await authorize(user, Permission.SITE_DEPLOY, "site", site_id, db)

    finished_runs = (
        db.query(PipelineRun)
        .filter(
            PipelineRun.site_id == site_id,
            PipelineRun.status.in_(["cancelled", "failed", "success"]),
        )
        .all()
    )

    deleted_count = 0
    for run in finished_runs:
        # Delete stages first (cascade may handle this, but be explicit)
        for stage in run.stages:
            db.delete(stage)
        db.delete(run)
        deleted_count += 1

    db.commit()
    return {"deleted": deleted_count, "site_id": str(site_id)}


@router.post("/api/v1/pipelines/{pipeline_run_id}/retry", status_code=202)
async def retry_pipeline(
    pipeline_run_id: uuid.UUID,
    db: Session = Depends(get_db),
    user: dict = Depends(require_auth),
):
    """Retry a failed or cancelled pipeline by creating a new run with the same parameters."""
    old_run = db.query(PipelineRun).filter(PipelineRun.id == pipeline_run_id).first()
    if not old_run:
        raise HTTPException(status_code=404, detail="Pipeline run not found")

    if old_run.status not in ("failed", "cancelled"):
        raise HTTPException(
            status_code=409,
            detail=f"Can only retry failed or cancelled pipelines, not: {old_run.status}",
        )

    await authorize(user, Permission.SITE_DEPLOY, "site", old_run.site_id, db)

    site = db.query(Site).filter(Site.id == old_run.site_id).first()
    if not site:
        raise HTTPException(status_code=404, detail="Site not found")
    new_run = await pipeline_queue.start_pipeline(
        db,
        site,
        user,
        # A retried rollback stays a rollback; anything else is a manual rebuild.
        trigger="rollback" if old_run.trigger == "rollback" else "manual",
        git_ref=old_run.git_ref,
        commit_sha=old_run.commit_sha,
        build_driver=old_run.build_driver,
        image_ref=old_run.image_ref if old_run.trigger == "rollback" else None,
        options=old_run.options if old_run.trigger == "rollback" else None,
    )

    return {
        "pipeline_run_id": str(new_run.id),
        "status": "pending",
        "message": "Pipeline retry enqueued.",
    }


# ── Rollback ─────────────────────────────────────────────────────


class RollbackRequest(BaseModel):
    """Pick the release to return to; defaults to the previous good one."""

    deployment_id: uuid.UUID | None = None
    version: int | None = None
    restore_env: bool = Field(
        True, description="Also put back the env vars that release ran with (False keeps today's)"
    )


def _load_site(db: Session, site_id: uuid.UUID) -> Site:
    site = db.query(Site).filter(Site.id == site_id).first()
    if not site:
        raise HTTPException(status_code=404, detail="Site not found")
    return site


def _pick(db: Session, site: Site, version: int | None, deployment_id: uuid.UUID | None):
    try:
        return releases.pick_target(db, site, version=version, deployment_id=deployment_id)
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e))


@router.get("/api/v1/sites/{site_id}/releases")
async def list_releases(
    site_id: uuid.UUID,
    limit: int = 30,
    db: Session = Depends(get_db),
    user: dict = Depends(require_auth),
):
    """Every version of the site, newest first: what ran, when, why, by whom,
    which env vars changed from the version before, and whether it can be
    rolled back to (its image is still available)."""
    await authorize(user, Permission.SITE_VIEW, "site", site_id, db)
    site = _load_site(db, site_id)
    rows = (
        db.query(Deployment)
        .filter(Deployment.site_id == site_id)
        .order_by(Deployment.version.desc())
        .limit(max(1, min(limit, 200)) + 1)
        .all()
    )
    try:
        import docker
        client = docker.from_env()
    except Exception:
        client = None
    current = db.get(Deployment, site.current_deployment_id) if site.current_deployment_id else None
    _, decisions = retention.site_plan(db, site)
    retention_by_id = {
        dec.release.id: {"keep": dec.keep, "reasons": dec.reasons, "will_clean": dec.to_clean}
        for dec in decisions
    }
    out = []
    for i, d in enumerate(rows[:limit]):
        older = rows[i + 1] if i + 1 < len(rows) else None
        snap = d.config_snapshot or {}
        prev_snap = (older.config_snapshot or {}) if older else {}
        env_changes = (
            releases.env_diff(prev_snap.get("runtime_env"), snap.get("runtime_env"))
            if older and "runtime_env" in snap and "runtime_env" in prev_snap else None
        )
        is_live = d.id == site.current_deployment_id
        availability = (
            await asyncio.to_thread(releases.image_availability, client, d.image_tag)
            if client and d.image_tag else ("missing" if not d.image_tag else "unknown")
        )
        out.append({
            "id": str(d.id),
            "version": d.version,
            "status": d.status,
            "is_live": is_live,
            "trigger": d.trigger,
            "restored_from_version": d.restored_from_version,
            "image": d.image_tag,
            "image_available": availability,
            "same_image_as_live": bool(current and d.image_tag and d.image_tag == current.image_tag),
            "source_ref": d.source_ref,
            "container_port": snap.get("container_port", d.container_port),
            "health_check_path": snap.get("health_check_path"),
            "env_keys": sorted((snap.get("runtime_env") or {}).keys()) if "runtime_env" in snap else None,
            "env_changes": env_changes,
            "has_config_snapshot": bool(snap),
            "deployed_by": d.deployed_by,
            "created_at": d.created_at.isoformat() if d.created_at else None,
            "deployed_at": d.deployed_at.isoformat() if d.deployed_at else None,
            "can_rollback": (not is_live and d.status in ("live", "rolled_back") and d.pruned_at is None
                             and bool(d.image_tag) and availability != "missing"),
            "pinned": bool(d.pinned),
            "pruned_at": d.pruned_at.isoformat() if d.pruned_at else None,
            "retention": retention_by_id.get(d.id),
            "error": (d.deploy_logs or "").split("\n", 1)[0][:500] if d.status == "failed" else None,
        })
    return out


@router.get("/api/v1/sites/{site_id}/rollback/preview")
async def rollback_preview(
    site_id: uuid.UUID,
    version: int | None = None,
    deployment_id: uuid.UUID | None = None,
    restore_env: bool = True,
    db: Session = Depends(get_db),
    user: dict = Depends(require_auth),
):
    """What a rollback would change (image, port, health path, env var names,
    source), without doing it. Defaults to the previous good release."""
    await authorize(user, Permission.SITE_VIEW, "site", site_id, db)
    site = _load_site(db, site_id)
    target = _pick(db, site, version, deployment_id)
    return releases.preview(db, site, target, restore_env=restore_env)


@router.post("/api/v1/sites/{site_id}/rollback", status_code=202)
async def rollback_site(
    site_id: uuid.UUID,
    body: RollbackRequest | None = None,
    db: Session = Depends(get_db),
    user: dict = Depends(require_auth),
):
    """Put back an earlier release: its image (no rebuild) and, by default, the
    config it ran with (port, health check path, env vars).

    Runs as a pipeline (trigger "rollback") whose build stages are skipped,
    so it is tracked, cancellable and retryable like any other deploy, and
    health-checked: if the old release doesn't come up, the current one stays.
    """
    await authorize(user, Permission.SITE_ROLLBACK, "site", site_id, db)
    site = _load_site(db, site_id)
    body = body or RollbackRequest()
    target = _pick(db, site, body.version, body.deployment_id)
    if body.restore_env and (target.config_snapshot or {}).get("runtime_env") is not None:
        # Putting env vars back changes secrets too: needs the env permission.
        if releases.env_diff(site.runtime_env, target.config_snapshot["runtime_env"]) != \
                {"added": [], "removed": [], "changed": []}:
            await authorize(user, Permission.SITE_ENV, "site", site_id, db)
    changes = releases.preview(db, site, target, restore_env=body.restore_env)

    run = await pipeline_queue.start_pipeline(
        db,
        site,
        user,
        trigger="rollback",
        git_ref=f"rollback:v{target.version}",
        image_ref=target.image_tag,
        options={"target_deployment_id": str(target.id), "restore_env": body.restore_env},
    )
    return {
        "pipeline_run_id": str(run.id),
        "status": "pending",
        "target_version": target.version,
        "target_deployment_id": str(target.id),
        "image": target.image_tag,
        "restore_env": body.restore_env,
        "changes": changes["changes"],
        "warnings": changes["warnings"],
        "message": f"Rolling back to v{target.version}. Track with GET /api/v1/pipelines/{run.id}",
    }


# ── Exec ─────────────────────────────────────────────────────────────

EXEC_OUTPUT_LIMIT = 64 * 1024


class ExecRequest(BaseModel):
    """A command to run inside the site's running container."""

    command: list[str] | str = Field(
        ..., description="argv list, or a string run with `sh -c`"
    )
    timeout: int = Field(30, ge=1, le=300, description="Seconds before the call returns")
    workdir: str | None = None
    user: str | None = None


@router.post("/api/v1/sites/{site_id}/exec")
async def exec_in_site(
    site_id: uuid.UUID,
    body: ExecRequest,
    db: Session = Depends(get_db),
    user: dict = Depends(require_auth),
):
    """Run a command in the live container and return its output.

    For diagnostics and one-off maintenance (inspect config, run a migration).
    Changes made this way are lost on the next deploy — put lasting changes in
    the source or env vars instead. Requires the `site:exec` permission.
    """
    await authorize(user, Permission.SITE_EXEC, "site", site_id, db)
    site = db.query(Site).filter(Site.id == site_id).first()
    if not site:
        raise HTTPException(status_code=404, detail="Site not found")

    argv = ["sh", "-c", body.command] if isinstance(body.command, str) else body.command
    if not argv:
        raise HTTPException(status_code=422, detail="command must not be empty")

    logger.info(
        "exec on site %s by %s (%s): %s",
        site.slug, user.get("sub"), user.get("token_name", "session"), argv,
    )
    # By name: it always points at the current container (restarts replace it)
    container_ref = container_manager.site_container_name(db, site)
    try:
        result = await asyncio.wait_for(
            asyncio.to_thread(
                container_manager.exec_in_container, container_ref, argv, body.workdir, body.user
            ),
            timeout=body.timeout,
        )
    except asyncio.TimeoutError:
        raise HTTPException(
            status_code=504,
            detail=f"Command still running after {body.timeout}s (it may continue in the container)",
        )
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e))

    exit_code, output = result
    truncated = len(output) > EXEC_OUTPUT_LIMIT
    return {
        "site_id": str(site_id),
        "exit_code": exit_code,
        "output": output[-EXEC_OUTPUT_LIMIT:],
        "truncated": truncated,
    }


# ── Registry Images ──────────────────────────────────────────────


@router.get("/api/v1/sites/{site_id}/images")
async def list_site_images(
    site_id: uuid.UUID,
    db: Session = Depends(get_db),
    user: dict = Depends(require_auth),
):
    """List Docker images in the registry for a site."""
    await authorize(user, Permission.SITE_VIEW, "site", site_id, db)

    site = db.query(Site).filter(Site.id == site_id).first()
    if not site:
        raise HTTPException(status_code=404, detail="Site not found")

    repo_name = f"ae-{site.slug}"
    import httpx

    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            # List tags for this site's repo
            resp = await client.get(f"http://registry:5000/v2/{repo_name}/tags/list")
            if resp.status_code == 404:
                return {"repository": repo_name, "tags": []}
            resp.raise_for_status()
            data = resp.json()
            return {"repository": repo_name, "tags": data.get("tags", [])}
    except httpx.ConnectError:
        return {"repository": repo_name, "tags": [], "error": "Registry unavailable"}
    except Exception as e:
        return {"repository": repo_name, "tags": [], "error": str(e)}
