"""
Health monitor — ARQ cron job that checks running sites every 30 seconds.

Escalation ladder (consecutive failures; each step fires once, and only with
the site's health_auto_remediate on):
  1-2 failures:  Log warning, record HealthEvent
  3 failures:    Restart container
  5 failures:    Roll back to the previous good release (a tracked pipeline run);
                 if there is none, rebuild git sites from source
  10 failures:   Alert (notification) and stop escalating

The failure count resets to 0 on any successful health check.
"""

import logging
from datetime import datetime, timezone

import httpx

from app.core.database import SessionLocal
from app.models.health_event import HealthEvent
from app.models.site import Site
from app.services import health_probe

logger = logging.getLogger(__name__)

# Escalation thresholds
RESTART_THRESHOLD = 3
ROLLBACK_THRESHOLD = 5
ALERT_THRESHOLD = 10


async def check_all_sites(ctx: dict) -> dict:
    """ARQ cron: health-check all running sites.

    Called every 30 seconds. Checks each site's health endpoint
    and escalates based on consecutive failure count.
    """
    db = SessionLocal()
    results = {"checked": 0, "healthy": 0, "unhealthy": 0, "actions": []}

    try:
        # Only check sites that are actually running
        sites = (
            db.query(Site)
            .filter(Site.status == "running")
            .filter(Site.host_port.isnot(None))
            .all()
        )

        for site in sites:
            try:
                result = await _check_site(db, site, ctx)
                results["checked"] += 1
                if result["healthy"]:
                    results["healthy"] += 1
                else:
                    results["unhealthy"] += 1
                    if result.get("action"):
                        results["actions"].append(
                            f"{site.slug}: {result['action']}"
                        )
            except Exception as e:
                logger.warning(f"Health check error for {site.slug}: {e}")

        return results

    finally:
        db.close()


async def _check_site(db, site: Site, ctx: dict) -> dict:
    """Check a single site's health endpoint and handle escalation."""
    now = datetime.now(timezone.utc)
    from app.services.container_manager import site_container_name

    urls = health_probe.candidate_urls(
        site.health_check_path,
        container_port=site.container_port,
        host_port=site.host_port,
        container_name=site_container_name(db, site),
    )

    start = now.timestamp()
    status_code, _url, err = await health_probe.probe(urls, timeout=5.0)
    response_ms = int((datetime.now(timezone.utc).timestamp() - start) * 1000)
    if status_code is None:
        status_code = 0
        if err:
            logger.debug(f"Health check for {site.slug} got no response: {err}")
    healthy = 200 <= status_code < 400
    action_taken = None

    # Update site health state
    site.last_health_check = now

    if healthy:
        # Reset failure count on success
        if site.health_failure_count > 0:
            logger.info(
                f"Site {site.slug} recovered after "
                f"{site.health_failure_count} failures"
            )
        site.health_failure_count = 0
        site.health_status = "healthy"
        site.last_healthy_at = now
    else:
        site.health_failure_count = (site.health_failure_count or 0) + 1
        failures = site.health_failure_count

        # Determine escalation action — only auto-remediate if enabled
        auto_heal = getattr(site, 'health_auto_remediate', False)

        site.health_status = "down" if failures >= ROLLBACK_THRESHOLD else "degraded"
        # Each step fires once (== threshold), not on every later check.
        step = {RESTART_THRESHOLD: "restart", ROLLBACK_THRESHOLD: "rollback",
                ALERT_THRESHOLD: "alert"}.get(failures)
        if step and not auto_heal:
            logger.warning(f"Site {site.slug} needs {step} ({failures} failures) — auto-remediation disabled")
        elif step == "alert":
            action_taken = "alert"
            await _escalate_alert(db, site)
        elif step == "rollback":
            if await _escalate_rollback(db, site, ctx):
                action_taken = "rollback"
            else:
                action_taken = "rebuild"
                await _escalate_rebuild(db, site, ctx)
        elif step == "restart":
            action_taken = "restart"
            await _escalate_restart(site)
        elif failures < RESTART_THRESHOLD:
            logger.warning(
                f"Site {site.slug} health check failed "
                f"({failures}/{RESTART_THRESHOLD} before restart)"
            )

    # Record health event
    event = HealthEvent(
        site_id=site.id,
        check_time=now,
        status_code=status_code,
        response_ms=response_ms,
        healthy=healthy,
        action_taken=action_taken,
    )
    db.add(event)
    db.commit()

    return {
        "healthy": healthy,
        "status_code": status_code,
        "response_ms": response_ms,
        "action": action_taken,
    }


async def _escalate_restart(site: Site):
    """Restart the container."""
    import docker
    from docker.errors import NotFound

    logger.warning(f"ESCALATION: Restarting {site.slug} (failures: {site.health_failure_count})")
    try:
        client = docker.from_env()
        if site.active_container_id:
            container = client.containers.get(site.active_container_id)
            container.restart(timeout=10)
        else:
            # Try by name pattern
            containers = client.containers.list(
                filters={"label": f"adhara.site_id={site.id}"}
            )
            if containers:
                containers[0].restart(timeout=10)
    except NotFound:
        logger.error(f"Container not found for restart: {site.slug}")
    except Exception as e:
        logger.error(f"Restart failed for {site.slug}: {e}")


async def _escalate_rebuild(db, site: Site, ctx: dict):
    """Trigger a new pipeline build.

    Only works for git_repo sites — docker_image sites have no source code
    to rebuild from, so we fall back to a container restart instead.
    """
    from arq import ArqRedis

    # For non-git sites, a rebuild makes no sense — fall back to restart
    if site.source_type != "git_repo":
        logger.info(
            f"Skipping rebuild for {site.slug} (source_type={site.source_type}), "
            f"falling back to container restart"
        )
        await _escalate_restart(site)
        return

    logger.warning(f"ESCALATION: Rebuilding {site.slug} (failures: {site.health_failure_count})")

    try:
        from app.models.pipeline import PipelineRun

        # Create a new pipeline run for the rebuild
        run = PipelineRun(
            site_id=site.id,
            tenant_id=site.tenant_id,
            trigger="health_rebuild",
            status="pending",
            triggered_by="health_monitor",
        )
        db.add(run)
        db.commit()
        db.refresh(run)

        # Enqueue the pipeline job
        redis: ArqRedis = ctx.get("redis")
        if redis:
            await redis.enqueue_job("run_pipeline", str(run.id))
            logger.info(f"Rebuild pipeline {run.id} enqueued for {site.slug}")
        else:
            logger.error("No Redis connection in worker context for rebuild")

    except Exception as e:
        logger.error(f"Rebuild escalation failed for {site.slug}: {e}")


async def _escalate_rollback(db, site: Site, ctx: dict) -> bool:
    """Roll back to the previous good release through the pipeline, so it is
    recorded, health-checked and restores that release's config. Returns
    False when there is nothing to roll back to."""
    from app.models.pipeline import PipelineRun
    from app.services import releases

    try:
        target = releases.pick_target(db, site)
    except (LookupError, ValueError) as e:
        logger.warning(f"No rollback for {site.slug}: {e}")
        return False

    logger.warning(
        f"ESCALATION: rolling back {site.slug} to v{target.version} "
        f"(failures: {site.health_failure_count})"
    )
    run = PipelineRun(
        site_id=site.id,
        tenant_id=site.tenant_id,
        trigger="rollback",
        git_ref=f"rollback:v{target.version}",
        image_ref=target.image_tag,
        status="pending",
        triggered_by="health_monitor",
        options={"target_deployment_id": str(target.id), "restore_env": True, "automatic": True},
    )
    db.add(run)
    db.commit()
    redis = ctx.get("redis")
    if not redis:
        logger.error("No Redis connection in worker context for rollback")
        return False
    await redis.enqueue_job("run_pipeline", str(run.id))
    return True


async def _escalate_alert(db, site: Site):
    """Send alert notifications."""
    from app.models.notification_config import NotificationConfig

    logger.critical(
        f"ALERT: Site {site.slug} has been down for "
        f"{site.health_failure_count} consecutive checks"
    )

    # Find notification configs for this site
    configs = (
        db.query(NotificationConfig)
        .filter(
            NotificationConfig.site_id == site.id,
            NotificationConfig.enabled.is_(True),
        )
        .all()
    )

    for config in configs:
        events = config.events or []
        if "health_alert" not in events and "all" not in events:
            continue

        try:
            if config.type == "webhook":
                async with httpx.AsyncClient(timeout=10.0) as client:
                    await client.post(
                        config.target,
                        json={
                            "event": "health_alert",
                            "site_id": str(site.id),
                            "site_slug": site.slug,
                            "failures": site.health_failure_count,
                            "health_status": site.health_status,
                            "last_healthy_at": (
                                site.last_healthy_at.isoformat()
                                if site.last_healthy_at
                                else None
                            ),
                        },
                    )
                    logger.info(f"Alert webhook sent to {config.target}")

            elif config.type == "slack":
                async with httpx.AsyncClient(timeout=10.0) as client:
                    await client.post(
                        config.target,
                        json={
                            "text": (
                                f":rotating_light: *Site Down Alert*\n"
                                f"Site `{site.slug}` has failed "
                                f"{site.health_failure_count} consecutive "
                                f"health checks.\n"
                                f"Status: {site.health_status}\n"
                                f"Last healthy: {site.last_healthy_at or 'Never'}"
                            ),
                        },
                    )
                    logger.info(f"Slack alert sent for {site.slug}")

        except Exception as e:
            logger.error(
                f"Failed to send {config.type} notification for {site.slug}: {e}"
            )
