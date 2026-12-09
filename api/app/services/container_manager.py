"""Container Manager — orchestrates deployments through DeployTarget implementations."""

import asyncio
import logging
from datetime import datetime, timezone

from sqlalchemy.orm import Session

from app.models.deployment import Deployment
from app.models.site import Site
from app.models.workspace import Workspace
from app.models.tenant import Tenant
from app.services import registry_auth, releases, storage
from app.services.deploy_target import DeployConfig
from app.services.local_deploy import LocalDeployTarget
from app.services.port_manager import allocate_port

logger = logging.getLogger(__name__)

# Singleton deploy targets
_local_target = LocalDeployTarget()


def _get_target(deploy_target: str):
    if deploy_target == "local":
        return _local_target
    raise ValueError(f"Unsupported deploy target: {deploy_target}")


def _container_name(tenant_slug: str, workspace_slug: str, site_slug: str) -> str:
    return f"ae-{tenant_slug}-{workspace_slug}-{site_slug}"


async def deploy_site(
    db: Session, site_id: str, *, reuse_current_image: bool = False, trigger: str | None = None
) -> Deployment:
    """Deploy a site: build/pull image, assign port, start container, create deployment record.

    reuse_current_image=True redeploys the image of the live deployment instead
    of rebuilding from source (used by restart, so env changes apply quickly and
    upload-based sites, which only the pipeline can build, restart correctly).
    """
    site = db.query(Site).filter(Site.id == site_id).first()
    if not site:
        raise ValueError("Site not found")

    workspace = db.query(Workspace).filter(Workspace.id == site.workspace_id).first()
    tenant = db.query(Tenant).filter(Tenant.id == site.tenant_id).first()

    # Auto-assign host port if not set
    if not site.host_port:
        site.host_port = allocate_port(db, str(site.id))
        db.flush()

    # Build runtime env: site vars + workspace Adhara Web vars (site vars take precedence)
    runtime_env = {}
    if workspace.adhara_api_url:
        runtime_env["ADHARA_API_URL"] = workspace.adhara_api_url
    # NOTE: Workspace API key is no longer injected into containers.
    # Use per-deployment scoped tokens instead (see PR-8/PR-16).
    runtime_env["ADHARA_PUBLIC_URL"] = f"http://localhost:{site.host_port}"
    # Site-level env vars override workspace defaults
    runtime_env.update(site.runtime_env or {})

    # Determine next version
    last_deploy = (
        db.query(Deployment)
        .filter(Deployment.site_id == site_id)
        .order_by(Deployment.version.desc())
        .first()
    )
    next_version = (last_deploy.version + 1) if last_deploy else 1

    # Create deployment record
    deployment = Deployment(
        site_id=site.id,
        tenant_id=site.tenant_id,
        version=next_version,
        source_ref=site.source_url,
        container_port=site.container_port,
        host_port=site.host_port,
        status="building",
        trigger=trigger or (releases.TRIGGER_RESTART if reuse_current_image else releases.TRIGGER_DEPLOY),
        config_snapshot=releases.snapshot(releases.site_config(site)),
    )
    db.add(deployment)
    site.status = "building"
    db.commit()
    db.refresh(deployment)

    # Restart: reuse the image that is already running, if we know it.
    current_image = None
    if reuse_current_image and site.current_deployment_id:
        current = db.get(Deployment, site.current_deployment_id)
        current_image = current.image_tag if current else None

    # Build deploy config
    config = DeployConfig(
        site_id=str(site.id),
        site_slug=site.slug,
        tenant_slug=tenant.slug,
        workspace_slug=workspace.slug,
        image_tag=current_image or (
            site.source_url if site.source_type in ("docker_image", "docker_registry") else None
        ),
        source_type="docker_image" if current_image else site.source_type,
        source_url=current_image or site.source_url,
        dockerfile_path=site.dockerfile_path or "Dockerfile",
        build_command=site.build_command,
        container_port=site.container_port,
        host_port=site.host_port,
        runtime_env=runtime_env,
        build_env=dict(site.build_env or {}),
        health_check_path=site.health_check_path,
        custom_domains=site.custom_domains or [],
    )
    image_to_pull = config.source_url if config.source_type in ("docker_image", "docker_registry") else None
    if image_to_pull:
        config.registry_auth = registry_auth.auth_for_image(
            db, image_to_pull, tenant_id=site.tenant_id, workspace_id=site.workspace_id
        )

    # Storage mounts (a misconfigured mount fails the deploy before anything stops)
    try:
        config.storage = storage.plan_for_site(db, site)
    except storage.StorageError as e:
        deployment.status = "failed"
        deployment.deploy_logs = f"Storage: {e}"
        site.status = "running" if site.current_deployment_id else "error"
        db.commit()
        logger.error(f"Site {site.slug} deploy failed: storage: {e}")
        return deployment

    # Execute deployment
    target = _get_target(site.deploy_target)
    deployment.status = "deploying"
    db.commit()

    result = await target.deploy(config)

    # Update records
    if result.success:
        releases.mark_live(db, site, deployment)
        deployment.image_tag = result.image_tag
        deployment.deployed_at = datetime.now(timezone.utc)
        deployment.build_logs = result.logs
        site.status = "running"
        site.current_deployment_id = deployment.id
        site.active_container_id = result.container_id
        logger.info(f"Site {site.slug} deployed successfully on port {result.host_port}")
    else:
        deployment.status = "failed"
        deployment.build_logs = result.logs
        deployment.deploy_logs = result.error
        # A failed new version that was swapped back out leaves the old one serving.
        site.status = "running" if result.restored_previous else "error"
        logger.error(f"Site {site.slug} deploy failed: {result.error}")

    db.commit()
    db.refresh(deployment)
    return deployment


async def stop_site(db: Session, site_id: str) -> None:
    """Stop a running site's container."""
    site = db.query(Site).filter(Site.id == site_id).first()
    if not site:
        raise ValueError("Site not found")

    workspace = db.query(Workspace).filter(Workspace.id == site.workspace_id).first()
    tenant = db.query(Tenant).filter(Tenant.id == site.tenant_id).first()
    name = _container_name(tenant.slug, workspace.slug, site.slug)

    target = _get_target(site.deploy_target)
    await target.stop(name)

    site.status = "stopped"
    db.commit()


async def remove_site_container(db: Session, site: Site) -> None:
    """Stop and remove a site's container (used when the site is deleted)."""
    workspace = db.query(Workspace).filter(Workspace.id == site.workspace_id).first()
    tenant = db.query(Tenant).filter(Tenant.id == site.tenant_id).first()
    if not workspace or not tenant:
        return
    target = _get_target(site.deploy_target)
    await target.remove(_container_name(tenant.slug, workspace.slug, site.slug))
    # The site's bucket-mount volumes (its data stays in the bucket)
    try:
        await asyncio.to_thread(storage.cleanup_bucket_volumes, storage._docker(), str(site.id), set())
    except Exception as e:
        logger.warning("Could not remove storage volumes of site %s: %s", site.id, e)


async def remove_containers_for(db: Session, *, workspace_id=None, tenant_id=None) -> None:
    """Remove the containers of every site in a workspace or tenant (before deleting it)."""
    q = db.query(Site)
    q = q.filter(Site.workspace_id == workspace_id) if workspace_id else q.filter(Site.tenant_id == tenant_id)
    for site in q.all():
        try:
            await remove_site_container(db, site)
        except Exception as e:
            logger.warning("Could not remove the container of site %s: %s", site.id, e)


async def restart_site(db: Session, site_id: str) -> Deployment:
    """Restart a site from its current image with its current config (env vars,
    port, health path) — recorded as a new release.

    The new container must pass its health check; if it doesn't, the running
    one is kept (see LocalDeployTarget.deploy). Returns the new release; its
    status is "failed" when the restart didn't take.
    """
    site = db.query(Site).filter(Site.id == site_id).first()
    if not site:
        raise ValueError("Site not found")

    return await deploy_site(db, site_id, reuse_current_image=True)


def site_container_name(db: Session, site: Site) -> str:
    """Name of a site's container (ae-{tenant}-{workspace}-{site})."""
    workspace = db.query(Workspace).filter(Workspace.id == site.workspace_id).first()
    tenant = db.query(Tenant).filter(Tenant.id == site.tenant_id).first()
    return _container_name(tenant.slug, workspace.slug, site.slug)


def exec_in_container(
    container_ref: str, argv: list[str], workdir: str | None = None, user: str | None = None
) -> tuple[int, str]:
    """Run argv in a running container (blocking). Returns (exit_code, output)."""
    import docker
    from docker.errors import NotFound

    client = docker.from_env()
    try:
        container = client.containers.get(container_ref)
    except NotFound:
        raise ValueError("Site container not found — deploy the site first")
    if container.status != "running":
        raise ValueError(f"Site container is {container.status}, not running")
    kwargs = {"demux": False}
    if workdir:
        kwargs["workdir"] = workdir
    if user:
        kwargs["user"] = user
    result = container.exec_run(argv, **kwargs)
    return result.exit_code, (result.output or b"").decode("utf-8", errors="replace")


async def get_site_logs(db: Session, site_id: str, tail: int = 100):
    """Get logs from a site's container."""
    site = db.query(Site).filter(Site.id == site_id).first()
    if not site:
        raise ValueError("Site not found")

    workspace = db.query(Workspace).filter(Workspace.id == site.workspace_id).first()
    tenant = db.query(Tenant).filter(Tenant.id == site.tenant_id).first()
    name = _container_name(tenant.slug, workspace.slug, site.slug)

    target = _get_target(site.deploy_target)
    lines = []
    async for line in target.logs(name, follow=False, tail=tail):
        lines.append(line)
    return lines


async def get_site_status(db: Session, site_id: str) -> dict:
    """Get container status for a site and sync DB if state drifted."""
    site = db.query(Site).filter(Site.id == site_id).first()
    if not site:
        raise ValueError("Site not found")

    workspace = db.query(Workspace).filter(Workspace.id == site.workspace_id).first()
    tenant = db.query(Tenant).filter(Tenant.id == site.tenant_id).first()
    name = _container_name(tenant.slug, workspace.slug, site.slug)

    target = _get_target(site.deploy_target)
    status = await target.status(name)

    # Sync DB status with actual container state
    _sync_site_status(db, site, status.get("status", "not_found"))

    return status


def _sync_site_status(db: Session, site: Site, container_status: str) -> None:
    """Update site.status in DB to match actual container state if they diverged."""
    # Map Docker container statuses to site statuses
    if container_status in ("running",):
        expected_db = "running"
    elif container_status in ("not_found", "exited", "dead", "removing"):
        expected_db = "stopped"
    elif container_status in ("created", "restarting"):
        expected_db = "deploying"
    elif container_status in ("paused",):
        expected_db = "stopped"
    else:
        return  # Unknown status, don't touch

    # Only correct drift — don't override transitional states like "building"/"deploying"
    if site.status in ("building", "deploying"):
        return

    if site.status != expected_db:
        logger.info(f"Status drift: site {site.slug} DB={site.status} Docker={container_status} → setting {expected_db}")
        site.status = expected_db
        db.commit()


async def sync_all_sites(db: Session) -> dict:
    """Sync all site statuses with actual container state. Run on API startup."""
    sites = db.query(Site).all()
    synced = 0
    for site in sites:
        if site.status in ("building", "deploying"):
            continue  # Don't interrupt active deployments

        workspace = db.query(Workspace).filter(Workspace.id == site.workspace_id).first()
        tenant = db.query(Tenant).filter(Tenant.id == site.tenant_id).first()
        if not workspace or not tenant:
            continue

        name = _container_name(tenant.slug, workspace.slug, site.slug)
        try:
            target = _get_target(site.deploy_target)
            status = await target.status(name)
            old_status = site.status
            _sync_site_status(db, site, status.get("status", "not_found"))
            if site.status != old_status:
                synced += 1
        except Exception as e:
            logger.warning(f"Failed to sync status for site {site.slug}: {e}")

    return {"total": len(sites), "synced": synced}
