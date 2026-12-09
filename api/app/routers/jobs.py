"""
Jobs — run a small program once and get its output.

  POST /api/v1/workspaces/{id}/jobs   — start a job (from files or an image)
  GET  /api/v1/workspaces/{id}/jobs   — list recent jobs
  GET  /api/v1/jobs/{id}              — status, exit code and output
  POST /api/v1/jobs/{id}/cancel       — stop a pending or running job

Pass `wait` (seconds) to POST to block until the job finishes, so a client can
start a program and read its output in a single call.
"""

import asyncio
import shlex
import time
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, model_validator
from sqlalchemy.orm import Session

from app.core.auth import require_auth
from app.core.authorize import authorize
from app.core.database import get_db
from app.core.permissions import Permission
from app.models.job import JOB_TERMINAL_STATUSES, Job
from app.models.workspace import Workspace
from app.schemas.source import Runtime, SourceFileIn
from app.services import pipeline_queue, source_uploads
from app.services.source_uploads import UploadError

router = APIRouter(tags=["jobs"])

MAX_WAIT_SECONDS = 120


class JobCreate(BaseModel):
    name: str = Field("job", max_length=255)
    files: list[SourceFileIn] | None = Field(None, description="Source to build and run")
    runtime: Runtime | None = Field(None, description="Generate a Dockerfile when files include none")
    image: str | None = Field(None, description="Existing image to run instead of files")
    command: list[str] | str | None = Field(
        None, description="argv list, or a string run with `sh -c`. Defaults to the image's CMD."
    )
    env: dict[str, str] = Field(default_factory=dict)
    timeout_seconds: int = Field(300, ge=1, le=1800)
    memory_mb: int = Field(512, ge=32, le=16384)
    cpus: float = Field(1.0, gt=0, le=16)
    network: bool = Field(True, description="Allow outbound network (never the engine's internal network)")
    wait: int = Field(0, ge=0, le=MAX_WAIT_SECONDS, description="Seconds to wait for completion")

    @model_validator(mode="after")
    def _one_source(self):
        if bool(self.files) == bool(self.image):
            raise ValueError("Provide exactly one of `files` or `image`")
        return self


class JobResponse(BaseModel):
    id: uuid.UUID
    workspace_id: uuid.UUID
    name: str
    status: str
    image: str | None
    image_ref: str | None
    command: list | None
    timeout_seconds: int
    memory_mb: int
    cpus: str
    network: bool
    exit_code: int | None
    logs: str | None
    build_logs: str | None
    error: str | None
    created_by: str | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None

    model_config = {"from_attributes": True}


class JobSummary(BaseModel):
    id: uuid.UUID
    name: str
    status: str
    exit_code: int | None
    created_at: datetime
    finished_at: datetime | None

    model_config = {"from_attributes": True}


def _argv(command: list[str] | str | None) -> list[str] | None:
    if command is None:
        return None
    return ["sh", "-c", command] if isinstance(command, str) else command


@router.post("/api/v1/workspaces/{workspace_id}/jobs", response_model=JobResponse, status_code=201)
async def create_job(
    workspace_id: uuid.UUID,
    body: JobCreate,
    db: Session = Depends(get_db),
    user: dict = Depends(require_auth),
):
    """Start a one-off program. Requires `workspace:run_jobs`."""
    await authorize(user, Permission.WORKSPACE_RUN_JOBS, "workspace", workspace_id, db)
    workspace = db.query(Workspace).filter(Workspace.id == workspace_id).first()
    if not workspace:
        raise HTTPException(status_code=404, detail="Workspace not found")

    argv = _argv(body.command)
    upload_id = None
    if body.files:
        try:
            files = source_uploads.files_from_json([f.model_dump() for f in body.files])
            start = body.command if isinstance(body.command, str) else (
                shlex.join(body.command) if body.command else None
            )
            files, _ = source_uploads.apply_runtime(files, body.runtime, port=None, start_command=start)
            upload = source_uploads.store(
                db, files,
                tenant_id=workspace.tenant_id, workspace_id=workspace_id,
                site_id=None, created_by=user.get("sub"),
            )
        except UploadError as e:
            db.rollback()
            raise HTTPException(status_code=422, detail=str(e))
        upload_id = upload.id

    job = Job(
        tenant_id=workspace.tenant_id,
        workspace_id=workspace_id,
        name=body.name,
        status="pending",
        upload_id=upload_id,
        image=body.image,
        command=argv,
        env=body.env,
        timeout_seconds=body.timeout_seconds,
        memory_mb=body.memory_mb,
        cpus=f"{body.cpus:g}",
        network=body.network,
        created_by=user.get("sub"),
    )
    db.add(job)
    db.commit()
    db.refresh(job)

    try:
        await pipeline_queue.enqueue("run_job", str(job.id))
    except HTTPException:
        job.status = "failed"
        job.error = "Could not enqueue job"
        db.commit()
        raise

    if body.wait:
        deadline = time.monotonic() + body.wait
        while time.monotonic() < deadline:
            await asyncio.sleep(1)
            db.refresh(job)
            if job.status in JOB_TERMINAL_STATUSES:
                break
    return job


@router.get("/api/v1/workspaces/{workspace_id}/jobs", response_model=list[JobSummary])
async def list_jobs(
    workspace_id: uuid.UUID,
    limit: int = 20,
    db: Session = Depends(get_db),
    user: dict = Depends(require_auth),
):
    await authorize(user, Permission.WORKSPACE_VIEW, "workspace", workspace_id, db)
    return (
        db.query(Job)
        .filter(Job.workspace_id == workspace_id)
        .order_by(Job.created_at.desc())
        .limit(min(limit, 100))
        .all()
    )


def _get_job(db: Session, job_id: uuid.UUID) -> Job:
    job = db.query(Job).filter(Job.id == job_id).first()
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    return job


@router.get("/api/v1/jobs/{job_id}", response_model=JobResponse)
async def get_job(
    job_id: uuid.UUID,
    wait: int = 0,
    db: Session = Depends(get_db),
    user: dict = Depends(require_auth),
):
    """Get a job. `wait` (seconds, max 120) blocks until it finishes."""
    job = _get_job(db, job_id)
    await authorize(user, Permission.WORKSPACE_VIEW, "workspace", job.workspace_id, db)
    deadline = time.monotonic() + min(max(wait, 0), MAX_WAIT_SECONDS)
    while job.status not in JOB_TERMINAL_STATUSES and time.monotonic() < deadline:
        await asyncio.sleep(1)
        db.refresh(job)
    return job


@router.post("/api/v1/jobs/{job_id}/cancel", response_model=JobResponse)
async def cancel_job(
    job_id: uuid.UUID,
    db: Session = Depends(get_db),
    user: dict = Depends(require_auth),
):
    job = _get_job(db, job_id)
    await authorize(user, Permission.WORKSPACE_RUN_JOBS, "workspace", job.workspace_id, db)
    if job.status in JOB_TERMINAL_STATUSES:
        raise HTTPException(status_code=409, detail=f"Job already {job.status}")
    job.status = "cancelled"
    job.finished_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(job)
    return job
