"""
Job runner — ARQ task that runs a one-off program to completion.

  1. If the job has uploaded source: extract it and `docker build` an image.
     Otherwise pull `job.image` if it is not present.
  2. Run the container with the job's command, env and resource limits.
     Jobs never join the engine's internal network: with network=True they
     get the default bridge (outbound internet only), otherwise no network.
  3. Poll until it exits, times out, or the job is cancelled; capture the
     exit code and output; always remove the container (and a built image).
"""

import asyncio
import logging
import shutil
import time
from datetime import datetime, timezone

import docker
from docker.errors import NotFound

from app.core.database import SessionLocal
from app.models.job import JOB_TERMINAL_STATUSES, Job
from app.services import registry_auth, source_uploads

logger = logging.getLogger(__name__)

LOG_LIMIT = 1024 * 1024  # keep the last 1 MB of output
POLL_SECONDS = 1.0


def _tail(text: str, limit: int = LOG_LIMIT) -> str:
    if len(text) <= limit:
        return text
    return "[... output truncated ...]\n" + text[-limit:]


def _finish(db, job: Job, status: str, **fields) -> None:
    job.status = status
    job.finished_at = datetime.now(timezone.utc)
    for k, v in fields.items():
        setattr(job, k, v)
    db.commit()


def _build_image(client, job: Job, archive: bytes) -> tuple[str, str]:
    """Build an image from uploaded source. Returns (tag, build_log)."""
    src = source_uploads.extract_to_tempdir(archive)
    tag = f"ae-job-{str(job.id)[:12]}:latest"
    lines: list[str] = []
    try:
        _, output = client.images.build(path=src, tag=tag, rm=True, forcerm=True)
        for chunk in output:
            line = (chunk.get("stream") or "").rstrip()
            if line:
                lines.append(line)
    except docker.errors.BuildError as e:
        for chunk in e.build_log or []:
            line = (chunk.get("stream") or chunk.get("error") or "").rstrip()
            if line:
                lines.append(line)
        raise RuntimeError(f"Build failed: {e.msg}\n" + "\n".join(lines[-40:])) from e
    finally:
        shutil.rmtree(src, ignore_errors=True)
    return tag, "\n".join(lines)


async def run_job(ctx: dict, job_id: str) -> dict:
    """ARQ task: build (if needed) and run a Job to completion."""
    db = SessionLocal()
    client = docker.from_env()
    container = None
    built_tag = None
    try:
        job = db.query(Job).filter(Job.id == job_id).first()
        if not job:
            return {"status": "error", "error": "job not found"}
        if job.status in JOB_TERMINAL_STATUSES:
            return {"status": job.status}

        job.status = "building"
        job.started_at = datetime.now(timezone.utc)
        db.commit()

        # ── Image ───────────────────────────────────────────────
        if job.upload_id:
            upload = source_uploads.get(db, job.upload_id)
            if upload is None:
                _finish(db, job, "failed", error="Uploaded source no longer exists")
                return {"status": "failed"}
            try:
                built_tag, build_log = await asyncio.to_thread(_build_image, client, job, upload.archive)
            except Exception as e:
                _finish(db, job, "failed", error=str(e)[-8000:])
                return {"status": "failed"}
            job.build_logs = _tail(build_log, 256 * 1024)
            image = built_tag
        else:
            pull_log: list[str] = []
            try:
                image = registry_auth.validate_image_ref(job.image)
                auth = registry_auth.auth_for_image(
                    db, image, tenant_id=job.tenant_id, workspace_id=job.workspace_id
                )
                image = await asyncio.to_thread(
                    registry_auth.ensure_image, client, image, auth, log=pull_log.append
                )
            except (ValueError, registry_auth.RegistryError) as e:
                job.build_logs = "\n".join(pull_log)
                _finish(db, job, "failed", error=str(e))
                return {"status": "failed"}
            job.build_logs = "\n".join(pull_log)
        job.image_ref = image
        db.commit()  # keep image_ref/build_logs; the refresh below re-reads the row

        db.refresh(job)
        if job.status == "cancelled":
            return {"status": "cancelled"}

        # ── Run ─────────────────────────────────────────────────
        job.status = "running"
        db.commit()
        container = await asyncio.to_thread(
            client.containers.run,
            image,
            command=job.command or None,
            environment=job.env or {},
            detach=True,
            name=f"ae-job-{job.id}",
            labels={"adhara.engine": "true", "adhara.job_id": str(job.id)},
            mem_limit=f"{job.memory_mb}m",
            nano_cpus=int(float(job.cpus) * 1e9),
            network_mode="bridge" if job.network else "none",
            pids_limit=512,
        )

        deadline = time.monotonic() + job.timeout_seconds
        outcome = None
        while outcome is None:
            await asyncio.sleep(POLL_SECONDS)
            await asyncio.to_thread(container.reload)
            if container.status in ("exited", "dead"):
                outcome = "exited"
                break
            db.refresh(job)
            if job.status == "cancelled":
                outcome = "cancelled"
            elif time.monotonic() > deadline:
                outcome = "timed_out"
        if outcome != "exited":
            await asyncio.to_thread(container.kill)

        logs = (await asyncio.to_thread(container.logs, stdout=True, stderr=True)).decode(
            "utf-8", errors="replace"
        )
        await asyncio.to_thread(container.reload)
        exit_code = container.attrs.get("State", {}).get("ExitCode")

        if outcome == "cancelled":
            _finish(db, job, "cancelled", logs=_tail(logs), exit_code=exit_code)
        elif outcome == "timed_out":
            _finish(
                db, job, "timed_out", logs=_tail(logs), exit_code=exit_code,
                error=f"Killed after {job.timeout_seconds}s timeout",
            )
        else:
            oom = container.attrs.get("State", {}).get("OOMKilled")
            _finish(
                db, job, "succeeded" if exit_code == 0 else "failed",
                logs=_tail(logs), exit_code=exit_code,
                error=(f"Out of memory (limit {job.memory_mb} MB)" if oom else None),
            )
        return {"status": job.status, "exit_code": exit_code}

    except Exception as e:
        logger.exception("Job %s crashed", job_id)
        try:
            job = db.query(Job).filter(Job.id == job_id).first()
            if job and job.status not in JOB_TERMINAL_STATUSES:
                _finish(db, job, "failed", error=str(e))
        except Exception:
            pass
        return {"status": "failed", "error": str(e)}

    finally:
        if container is not None:
            try:
                await asyncio.to_thread(container.remove, force=True)
            except NotFound:
                pass
            except Exception:
                logger.warning("Could not remove job container for %s", job_id)
        if built_tag:
            try:
                await asyncio.to_thread(client.images.remove, built_tag, force=True)
            except Exception:
                pass
        db.close()
