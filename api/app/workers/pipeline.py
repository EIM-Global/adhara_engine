"""
Pipeline orchestrator — ARQ task that runs the full build pipeline.

Stages: clone -> scan -> build -> push -> deploy

Each stage creates/updates PipelineStage records for tracking.
On success, creates a Deployment record and triggers blue-green deploy.
On failure, records the error and stops the pipeline.
"""

import asyncio
import logging
import os
import re
import shutil
import time
from datetime import datetime, timezone

from sqlalchemy.orm import Session

from app.core.database import SessionLocal
from app.models.deployment import Deployment
from app.models.pipeline import PipelineRun, PipelineStage
from app.models.site import Site
from app.models.tenant import Tenant
from app.models.workspace import Workspace
from app.services import registry_auth, releases, retention, source_uploads, storage
from app.services.build_drivers import get_build_driver
from app.services.build_drivers.base import BuildRequest
from app.services.scan_drivers import get_scan_driver
from app.services.scan_drivers.base import ScanRequest
from app.services.deploy_target import DeployConfig
from app.services.local_deploy import LocalDeployTarget
from app.services.port_manager import allocate_port

logger = logging.getLogger(__name__)

_TOKEN_PATTERNS = [
    re.compile(r'https://[^@\s]+@', re.IGNORECASE),  # https://TOKEN@github.com
    re.compile(r'(ghp_|gho_|github_pat_)[A-Za-z0-9_]+'),  # GitHub tokens
    re.compile(r'(glpat-)[A-Za-z0-9\-_]+'),  # GitLab tokens
    re.compile(r'(ae_live_|ae_test_)[A-Za-z0-9_]+'),  # Adhara Engine tokens
]


def _sanitize_log(text: str) -> str:
    """Remove sensitive tokens from log output."""
    for pattern in _TOKEN_PATTERNS:
        text = pattern.sub('[REDACTED]', text)
    return text

# Stage definitions: (name, order)
PIPELINE_STAGES = [
    ("clone", 0),
    ("scan", 1),
    ("build", 2),
    ("push", 3),
    ("deploy", 4),
]


async def run_pipeline(ctx: dict, pipeline_run_id: str) -> dict:
    """ARQ task: execute the full build pipeline for a PipelineRun.

    Args:
        ctx: ARQ context (contains redis connection)
        pipeline_run_id: UUID of the PipelineRun to execute

    Returns:
        dict with status and deployment_id (if successful)
    """
    db = SessionLocal()
    build_request: BuildRequest | None = None

    try:
        # Load pipeline run and related objects
        run = db.query(PipelineRun).filter(PipelineRun.id == pipeline_run_id).first()
        if not run:
            logger.error(f"PipelineRun {pipeline_run_id} not found")
            return {"status": "error", "error": "PipelineRun not found"}

        site = db.query(Site).filter(Site.id == run.site_id).first()
        if not site:
            _fail_run(db, run, "Site not found")
            return {"status": "error", "error": "Site not found"}

        workspace = db.query(Workspace).filter(Workspace.id == site.workspace_id).first()
        tenant = db.query(Tenant).filter(Tenant.id == site.tenant_id).first()

        # Mark run as running
        run.status = "running"
        run.started_at = datetime.now(timezone.utc)
        site.status = "building"
        db.commit()

        # Create all stage records upfront
        stages = {}
        for name, order in PIPELINE_STAGES:
            stage = PipelineStage(
                pipeline_run_id=run.id,
                name=name,
                order=order,
                status="pending",
            )
            db.add(stage)
            stages[name] = stage
        db.commit()

        # Get the build driver
        driver_name = site.build_driver or run.build_driver
        driver = get_build_driver(driver_name)
        run.build_driver = driver_name or "local_docker"
        db.commit()

        # Build the request
        build_request = BuildRequest(
            site_id=str(site.id),
            site_slug=site.slug,
            tenant_slug=tenant.slug,
            workspace_slug=workspace.slug,
            source_type=site.source_type,
            source_url=site.source_url,
            git_ref=run.git_ref or f"refs/heads/{site.git_branch or 'main'}",
            commit_sha=run.commit_sha,
            git_token_username=site.git_token_username,
            git_token=site.git_token,
            dockerfile_path=site.dockerfile_path or "Dockerfile",
            build_command=site.build_command,
            build_env=dict(site.build_env or {}),
            scan_enabled=site.scan_enabled,
            scan_fail_on=site.scan_fail_on or "critical",
            # Registry the daemon pushes to; "" disables pushing. An unreachable
            # local registry (optional compose profile) falls back to the local image.
            registry_url=os.environ.get("ADHARA_PIPELINE_REGISTRY", "localhost:5000") or None,
        )

        if run.trigger == "rollback" and run.image_ref:
            # Rollback: redeploy an image that was already built and pushed.
            for name in ("clone", "scan", "build", "push"):
                _skip_stage(db, stages[name], f"Rollback to {run.image_ref} — nothing to build")
            final_image = run.image_ref
        else:
            final_image = await _build_image(db, run, site, stages, driver, build_request)
            if final_image is None:
                return {"status": "failed", "error": "Build failed"}

        # ── Stage 5: Deploy ───────────────────────────────────────
        deploy_result, restored = await _run_deploy_stage(
            db, stages["deploy"], site, workspace, tenant, final_image, run
        )
        if not deploy_result:
            if restored:
                # The new version didn't take (failed health check, storage, image) and
                # the previous one is still serving: the site stays up on the release it had.
                _fail_run(db, run, "Deploy failed; the previous version is still serving")
                site.status = "running"
                db.commit()
                return {"status": "failed", "error": "Deploy failed; the previous version is still serving"}
            _fail_run(db, run, "Deploy failed", site=site)
            return {"status": "failed", "error": "Deploy failed"}

        # Pipeline succeeded
        run.status = "succeeded"
        run.finished_at = datetime.now(timezone.utc)
        run.deployment_id = deploy_result.id
        site.status = "running"
        site.last_deployed_sha = run.commit_sha
        db.commit()

        logger.info(
            f"Pipeline {run.id} succeeded for site {site.slug} "
            f"-> deployment {deploy_result.id}"
        )

        # Apply the site's release retention policy now that a new release is live.
        try:
            report = await asyncio.to_thread(retention.apply_site, db, site)
            if report["cleaned"]:
                logger.info("Retention: cleaned %d old release(s) of %s", len(report["cleaned"]), site.slug)
        except Exception:
            db.rollback()
            logger.exception("Retention cleanup after deploy failed for %s", site.slug)

        return {
            "status": "succeeded",
            "deployment_id": str(deploy_result.id),
            "image": final_image,
        }

    except Exception as e:
        logger.exception(f"Pipeline {pipeline_run_id} crashed: {_sanitize_log(str(e))}")
        try:
            run = db.query(PipelineRun).filter(PipelineRun.id == pipeline_run_id).first()
            if run:
                _fail_run(db, run, str(e))
        except Exception:
            pass
        return {"status": "failed", "error": str(e)}

    finally:
        # Clean up the working copy (git clone or extracted upload)
        if build_request is not None and build_request.source_dir:
            shutil.rmtree(build_request.source_dir, ignore_errors=True)
        db.close()


async def _build_image(
    db: Session,
    run: PipelineRun,
    site: Site,
    stages: dict[str, PipelineStage],
    driver,
    build_request: BuildRequest,
) -> str | None:
    """Run clone -> scan -> build -> push. Returns the image to deploy, or None
    after marking the run failed."""
    if site.source_type in IMAGE_SOURCES:
        return await _pull_site_image(db, run, site, stages, build_request)

    # Uploaded source: extract the stored archive before the clone stage so
    # every driver sees a ready working copy in build_request.source_dir.
    if site.source_type == "upload":
        upload_id = source_uploads.parse_ref(run.git_ref) or source_uploads.parse_ref(site.source_url)
        upload = source_uploads.get(db, upload_id) if upload_id else None
        if upload is None:
            _fail_run(db, run, "No uploaded source found for this site — push source first", site=site)
            return None
        build_request.source_dir = source_uploads.extract_to_tempdir(upload.archive)
        build_request.commit_sha = upload.digest
        run.git_ref = upload.ref
        run.commit_sha = upload.digest
        db.commit()

    # ── Stage 1: Clone ────────────────────────────────────────
    clone_result = await _run_stage(db, stages["clone"], driver.clone, build_request)
    if not clone_result.success:
        _fail_run(db, run, clone_result.error, site=site)
        return None
    source_dir = build_request.source_dir

    # Update commit SHA if we got it from clone
    if build_request.commit_sha and not run.commit_sha:
        run.commit_sha = build_request.commit_sha
        db.commit()

    # ── Stage 2: Scan (uses ScanDriver) ──────────────────────
    if build_request.scan_enabled and source_dir:
        scanner = get_scan_driver()  # Uses default (semgrep)
        scan_request = ScanRequest(
            site_id=str(site.id),
            site_slug=site.slug,
            source_dir=source_dir,
            fail_on=build_request.scan_fail_on,
            log_callback=build_request.log_callback,
        )
        scan_result = await _run_scan_stage(db, stages["scan"], scanner, scan_request)
        if not scan_result.success:
            _fail_run(db, run, scan_result.error, site=site)
            return None

        if scan_result.passed is False:
            stages["scan"].status = "failed"
            stages["scan"].error = "Scan found findings above threshold"
            stages["scan"].metadata_ = {
                "findings_by_severity": scan_result.findings_by_severity,
                "total_findings": scan_result.total_findings,
            }
            db.commit()
            _fail_run(db, run, "Scan failed — findings above threshold", site=site)
            return None
    else:
        _skip_stage(db, stages["scan"], "Scanning disabled or no source directory")

    # ── Stage 3: Build ────────────────────────────────────────
    build_result = await _run_stage(db, stages["build"], driver.build, build_request, source_dir)
    if not build_result.success:
        _fail_run(db, run, build_result.error, site=site)
        return None

    image_tag = build_result.image_tag
    if not image_tag:
        _fail_run(db, run, "Build produced no image tag", site=site)
        return None

    # ── Stage 4: Push ─────────────────────────────────────────
    push_result = await _run_stage(db, stages["push"], driver.push, build_request, image_tag)
    if not push_result.success:
        _fail_run(db, run, push_result.error, site=site)
        return None

    # Use the registry-qualified tag if push succeeded
    final_image = push_result.image_tag or image_tag
    run.image_ref = final_image
    db.commit()
    return final_image


IMAGE_SOURCES = ("docker_image", "docker_registry")


def _docker_client():
    import docker

    return docker.from_env()


async def _pull_site_image(
    db: Session,
    run: PipelineRun,
    site: Site,
    stages: dict[str, PipelineStage],
    build_request: BuildRequest,
) -> str | None:
    """Image sites: no clone/scan/build — pull the image (with the workspace's or
    tenant's registry login) and deploy it pinned to its digest.

    docker_registry always pulls, so mutable tags like :latest pick up new
    pushes on every deploy; docker_image pulls only when the image is missing
    from the local daemon.
    """
    from app.services.build_drivers.base import BuildResult

    for name in ("clone", "scan"):
        _skip_stage(db, stages[name], f"Image source ({site.source_url}) — nothing to {name}")

    async def pull(_request: BuildRequest) -> BuildResult:
        start = time.monotonic()
        logs: list[str] = []

        def log(line: str) -> None:
            logs.append(line)
            if build_request.log_callback:
                build_request.log_callback("build", line)

        try:
            image_ref = registry_auth.validate_image_ref(site.source_url or "")
            auth = registry_auth.auth_for_image(
                db, image_ref, tenant_id=site.tenant_id, workspace_id=site.workspace_id
            )
            pinned = await asyncio.to_thread(
                registry_auth.ensure_image, _docker_client(), image_ref, auth,
                always_pull=site.source_type == "docker_registry", log=log,
            )
        except (ValueError, registry_auth.RegistryError) as e:
            return BuildResult(success=False, error=str(e), build_logs="\n".join(logs),
                               build_duration_ms=int((time.monotonic() - start) * 1000))
        return BuildResult(success=True, image_tag=pinned, build_logs="\n".join(logs),
                           build_duration_ms=int((time.monotonic() - start) * 1000))

    result = await _run_stage(db, stages["build"], pull, build_request)
    if not result.success:
        _fail_run(db, run, result.error, site=site)
        return None
    _skip_stage(db, stages["push"], "Image already lives in a registry — not mirrored")

    image = result.image_tag
    run.image_ref = image
    if "@sha256:" in image:
        run.commit_sha = image.split("@", 1)[1][:64]
    db.commit()
    return image


def _skip_stage(db: Session, stage: PipelineStage, reason: str) -> None:
    stage.status = "skipped"
    stage.logs = reason
    stage.finished_at = datetime.now(timezone.utc)
    db.commit()


async def _run_stage(db: Session, stage: PipelineStage, func, *args) -> object:
    """Execute a pipeline stage and update the stage record."""
    stage.status = "running"
    stage.started_at = datetime.now(timezone.utc)
    db.commit()

    start = time.monotonic()
    try:
        result = await func(*args)
        duration_ms = int((time.monotonic() - start) * 1000)

        stage.finished_at = datetime.now(timezone.utc)
        stage.duration_ms = duration_ms

        if result.success:
            stage.status = "passed"
            # Consolidate logs from the result
            stage.logs = (
                result.clone_logs or result.scan_logs
                or result.build_logs or result.push_logs or ""
            )
        else:
            stage.status = "failed"
            stage.error = result.error
            stage.logs = (
                result.clone_logs or result.scan_logs
                or result.build_logs or result.push_logs or ""
            )

        db.commit()
        return result

    except Exception as e:
        stage.status = "failed"
        stage.error = str(e)
        stage.finished_at = datetime.now(timezone.utc)
        stage.duration_ms = int((time.monotonic() - start) * 1000)
        db.commit()

        # Return a failed result
        from app.services.build_drivers.base import BuildResult
        return BuildResult(success=False, error=str(e))


async def _run_scan_stage(
    db: Session, stage: PipelineStage, scanner, scan_request
):
    """Execute the scan stage using a ScanDriver."""
    from app.services.scan_drivers.base import ScanResult

    stage.status = "running"
    stage.started_at = datetime.now(timezone.utc)
    db.commit()

    try:
        result = await scanner.scan(scan_request)

        stage.finished_at = datetime.now(timezone.utc)
        stage.duration_ms = result.duration_ms
        stage.logs = result.logs

        if result.success:
            if result.passed is None:
                stage.status = "skipped"
            elif result.passed:
                stage.status = "passed"
            else:
                stage.status = "failed"
                stage.error = "Findings above threshold"
        else:
            stage.status = "failed"
            stage.error = result.error

        db.commit()
        return result

    except Exception as e:
        stage.status = "failed"
        stage.error = str(e)
        stage.finished_at = datetime.now(timezone.utc)
        db.commit()
        return ScanResult(success=False, error=str(e))


async def _run_deploy_stage(
    db: Session,
    stage: PipelineStage,
    site: Site,
    workspace: Workspace,
    tenant: Tenant,
    image_tag: str,
    run: PipelineRun,
) -> tuple[Deployment | None, bool]:
    """Execute the deploy stage — create the release record and start its container.

    Returns (deployment or None, previous_version_restored)."""
    stage.status = "running"
    stage.started_at = datetime.now(timezone.utc)
    db.commit()

    start = time.monotonic()
    logs = []
    restored = False
    deployment = None

    try:
        cfg, rollback_of = releases.config_for_run(db, site, run)
        # Auto-assign host port if not set
        if not site.host_port:
            site.host_port = allocate_port(db, str(site.id))
            db.flush()

        # Determine next version
        last_deploy = (
            db.query(Deployment)
            .filter(Deployment.site_id == site.id)
            .order_by(Deployment.version.desc())
            .first()
        )
        next_version = (last_deploy.version + 1) if last_deploy else 1

        # Create deployment record
        is_rollback = run.trigger == "rollback"
        deployment = Deployment(
            site_id=site.id,
            tenant_id=site.tenant_id,
            version=next_version,
            source_ref=(rollback_of.source_ref if is_rollback and rollback_of else site.source_url),
            image_tag=image_tag,
            container_port=cfg["container_port"],
            host_port=site.host_port,
            status="deploying",
            deployed_by=run.triggered_by,
            trigger=releases.TRIGGER_ROLLBACK if is_rollback else releases.TRIGGER_BUILD,
            config_snapshot=releases.snapshot(cfg),
            restored_from_version=rollback_of.version if is_rollback and rollback_of else None,
        )
        db.add(deployment)
        db.commit()
        db.refresh(deployment)

        if is_rollback and rollback_of:
            logs.append(f"Release v{next_version}: rollback to v{rollback_of.version}"
                        + ("" if (run.options or {}).get("restore_env", True) else " (keeping current env vars)"))
        else:
            logs.append(f"Release v{next_version} created")

        # Build runtime env
        runtime_env = {}
        if workspace.adhara_api_url:
            runtime_env["ADHARA_API_URL"] = workspace.adhara_api_url
        # NOTE: Workspace API key is no longer injected into containers.
        # Use per-deployment scoped tokens instead (see PR-8/PR-16).
        runtime_env["ADHARA_PUBLIC_URL"] = f"http://localhost:{site.host_port}"
        runtime_env.update(cfg["runtime_env"])

        # Deploy using LocalDeployTarget (health-gated; restores the old container on failure)
        target = LocalDeployTarget()
        config = DeployConfig(
            site_id=str(site.id),
            site_slug=site.slug,
            tenant_slug=tenant.slug,
            workspace_slug=workspace.slug,
            image_tag=image_tag,
            source_type="docker_image",  # We already built the image
            source_url=image_tag,
            dockerfile_path=site.dockerfile_path or "Dockerfile",
            container_port=cfg["container_port"],
            host_port=site.host_port,
            runtime_env=runtime_env,
            health_check_path=cfg["health_check_path"],
            custom_domains=site.custom_domains or [],
        )

        try:
            config.storage = storage.plan_for_site(db, site)
        except storage.StorageError as e:
            # Nothing was stopped: the current version (if any) keeps serving.
            deployment.status = "failed"
            deployment.deploy_logs = f"Storage: {e}"
            stage.status = "failed"
            stage.error = f"Storage: {e}"
            stage.logs = "\n".join(logs + [f"Storage: {e}"])
            stage.finished_at = datetime.now(timezone.utc)
            stage.duration_ms = int((time.monotonic() - start) * 1000)
            db.commit()
            return None, site.current_deployment_id is not None

        # Make sure the image is present (a rollback/redeploy target may have been
        # pruned); pull it with the stored registry login if not.
        try:
            await asyncio.to_thread(
                registry_auth.ensure_image, target.client, image_tag,
                registry_auth.auth_for_image(db, image_tag, tenant_id=site.tenant_id,
                                             workspace_id=site.workspace_id),
                log=logs.append,
            )
        except registry_auth.RegistryError as e:
            deployment.status = "failed"
            deployment.deploy_logs = str(e)
            raise RuntimeError(str(e)) from e

        result = await target.deploy(config)

        duration_ms = int((time.monotonic() - start) * 1000)

        if result.logs:
            logs.append(result.logs)
        if result.success:
            releases.mark_live(db, site, deployment)
            deployment.deployed_at = datetime.now(timezone.utc)
            deployment.build_logs = "\n".join(logs)
            site.current_deployment_id = deployment.id
            site.active_container_id = result.container_id
            if is_rollback:
                releases.apply_config(site, cfg)
                # Point an upload-based site back at the restored source, so
                # "read deployed source" and the next push start from it.
                if rollback_of and source_uploads.parse_ref(rollback_of.source_ref):
                    site.source_url = rollback_of.source_ref

            stage.status = "passed"
            logs.append(f"Container started: {result.container_id}")
            stage.logs = "\n".join(logs)
        else:
            restored = result.restored_previous
            deployment.status = "failed"
            deployment.deploy_logs = (result.error or "") + ("\n\n" + result.logs if result.logs else "")

            stage.status = "failed"
            stage.error = result.error
            stage.logs = "\n".join(logs)

        stage.finished_at = datetime.now(timezone.utc)
        stage.duration_ms = duration_ms
        db.commit()

        return (deployment if result.success else None), restored

    except Exception as e:
        logger.exception(f"Deploy stage failed: {e}")
        if deployment is not None and deployment.status == "deploying":
            deployment.status = "failed"
            deployment.deploy_logs = str(e)
        stage.status = "failed"
        stage.error = str(e)
        stage.finished_at = datetime.now(timezone.utc)
        stage.duration_ms = int((time.monotonic() - start) * 1000)
        db.commit()
        return None, False


def _fail_run(
    db: Session, run: PipelineRun, error: str, site: Site | None = None
):
    """Mark a pipeline run as failed."""
    run.status = "failed"
    run.finished_at = datetime.now(timezone.utc)
    if site:
        site.status = "error"
    db.commit()
    logger.error(f"Pipeline {run.id} failed: {_sanitize_log(error)}")
