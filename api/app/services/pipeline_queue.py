"""
Queueing helpers shared by every endpoint that starts background work.

All deploy-like actions (manual deploy, source push, retry, rollback) create a
PipelineRun and enqueue `run_pipeline`; jobs enqueue `run_job`. Keeping this in
one place means one Redis pool and one consistent failure mode (the run is
marked failed and the client gets a 503 if Redis is unreachable).
"""

from __future__ import annotations

from arq import ArqRedis
from arq.connections import RedisSettings, create_pool
from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.pipeline import PipelineRun
from app.models.site import Site

_arq_pool: ArqRedis | None = None


def _redis_settings() -> RedisSettings:
    url = settings.redis_url.replace("redis://", "")
    parts = url.split("/")
    database = int(parts[1]) if len(parts) > 1 and parts[1] else 0
    host, port = (parts[0].rsplit(":", 1) + ["6379"])[:2]
    return RedisSettings(host=host, port=int(port), database=database)


async def get_pool() -> ArqRedis:
    """Get or create the ARQ Redis connection pool."""
    global _arq_pool
    if _arq_pool is None:
        _arq_pool = await create_pool(_redis_settings())
    return _arq_pool


async def enqueue(function: str, *args) -> None:
    """Enqueue an ARQ job; raises 503 if Redis is unavailable."""
    try:
        pool = await get_pool()
        await pool.enqueue_job(function, *args)
    except Exception as e:  # pragma: no cover - depends on Redis
        raise HTTPException(status_code=503, detail=f"Failed to enqueue {function}: {e}") from e


async def start_pipeline(
    db: Session,
    site: Site,
    user: dict,
    *,
    trigger: str = "manual",
    git_ref: str | None = None,
    commit_sha: str | None = None,
    build_driver: str | None = None,
    image_ref: str | None = None,
    options: dict | None = None,
) -> PipelineRun:
    """Create a PipelineRun for a site and enqueue it."""
    run = PipelineRun(
        site_id=site.id,
        tenant_id=site.tenant_id,
        trigger=trigger,
        git_provider=site.git_provider,
        git_ref=git_ref,
        commit_sha=commit_sha,
        status="pending",
        build_driver=build_driver or site.build_driver,
        image_ref=image_ref,
        options=options,
        triggered_by=user.get("sub", "unknown"),
    )
    db.add(run)
    db.commit()
    db.refresh(run)
    try:
        await enqueue("run_pipeline", str(run.id))
    except HTTPException:
        run.status = "failed"
        db.commit()
        raise
    return run
