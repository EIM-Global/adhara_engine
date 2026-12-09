"""Releases: every deployment is a version of a site — its image plus the
configuration it ran with — so any earlier version can be put back exactly.

A deployment's config_snapshot holds the container port, health check path
and runtime env vars it was started with. Rolling back redeploys the earlier
image and, by default, that configuration too (env vars can be kept as they
are with restore_env=False, e.g. after rotating a secret).
"""

from __future__ import annotations

import uuid

from sqlalchemy.orm import Session

from app.models.deployment import Deployment
from app.models.pipeline import PipelineRun
from app.models.site import Site

# Deployment.trigger values
TRIGGER_BUILD = "build"        # new code / image (pipeline)
TRIGGER_ROLLBACK = "rollback"  # an earlier release put back
TRIGGER_RESTART = "restart"    # same image, current config (env change, restart)
TRIGGER_DEPLOY = "deploy"      # direct deploy outside the pipeline


def site_config(site: Site) -> dict:
    return {
        "container_port": site.container_port,
        "health_check_path": site.health_check_path,
        "runtime_env": dict(site.runtime_env or {}),
    }


def snapshot(cfg: dict) -> dict:
    return {
        "container_port": cfg.get("container_port"),
        "health_check_path": cfg.get("health_check_path"),
        "runtime_env": dict(cfg.get("runtime_env") or {}),
    }


def rollback_target(db: Session, site: Site, run: PipelineRun) -> Deployment | None:
    """The release a rollback run puts back."""
    opts = run.options or {}
    if opts.get("target_deployment_id"):
        try:
            return db.get(Deployment, uuid.UUID(str(opts["target_deployment_id"])))
        except ValueError:
            return None
    if run.image_ref:  # older runs: match by image
        return (
            db.query(Deployment)
            .filter(Deployment.site_id == site.id, Deployment.image_tag == run.image_ref)
            .order_by(Deployment.version.desc())
            .first()
        )
    return None


def config_for_run(db: Session, site: Site, run: PipelineRun) -> tuple[dict, Deployment | None]:
    """Config a pipeline run deploys with: the site's, or for a rollback the target release's."""
    cfg = site_config(site)
    if run.trigger != "rollback":
        return cfg, None
    target = rollback_target(db, site, run)
    snap = (target.config_snapshot if target else None) or {}
    if snap:
        if snap.get("container_port"):
            cfg["container_port"] = snap["container_port"]
        if snap.get("health_check_path"):
            cfg["health_check_path"] = snap["health_check_path"]
        if (run.options or {}).get("restore_env", True) and "runtime_env" in snap:
            cfg["runtime_env"] = dict(snap["runtime_env"] or {})
    elif target and target.container_port:
        cfg["container_port"] = target.container_port
    return cfg, target


def apply_config(site: Site, cfg: dict) -> None:
    """Make a restored release's config the site's current config."""
    site.container_port = cfg["container_port"]
    site.health_check_path = cfg["health_check_path"]
    site.runtime_env = dict(cfg["runtime_env"])


def env_diff(current: dict | None, target: dict | None) -> dict:
    """Which env var names a switch from current to target adds, removes or changes (no values)."""
    current, target = current or {}, target or {}
    return {
        "added": sorted(k for k in target if k not in current),
        "removed": sorted(k for k in current if k not in target),
        "changed": sorted(k for k in target if k in current and target[k] != current[k]),
    }


def pick_target(
    db: Session, site: Site, *, version: int | None = None, deployment_id: uuid.UUID | None = None
) -> Deployment:
    """Release to roll back to: the one asked for, else the previous successful one.

    Raises LookupError (nothing to roll back to) or ValueError (already live).
    """
    query = db.query(Deployment).filter(Deployment.site_id == site.id, Deployment.image_tag.isnot(None))
    if deployment_id:
        target = query.filter(Deployment.id == deployment_id).first()
    elif version is not None:
        target = query.filter(Deployment.version == version).first()
    else:
        current = db.get(Deployment, site.current_deployment_id) if site.current_deployment_id else None
        prev = query.filter(Deployment.status.in_(("live", "rolled_back")), Deployment.pruned_at.is_(None))
        if current:
            prev = prev.filter(Deployment.version < current.version, Deployment.image_tag != current.image_tag)
        target = prev.order_by(Deployment.version.desc()).first()
    if target is None:
        raise LookupError("No earlier release with a built image to roll back to")
    if target.pruned_at is not None:
        raise ValueError(f"v{target.version} was cleaned up by the release retention policy and can no "
                         "longer be rolled back to; pin releases you want to keep")
    if target.status == "failed":
        raise ValueError(f"v{target.version} never ran successfully; pick a release that did")
    if target.id == site.current_deployment_id:
        raise ValueError(f"v{target.version} is already the live release")
    return target


def preview(db: Session, site: Site, target: Deployment, *, restore_env: bool = True) -> dict:
    """What rolling back to target would change, without doing it."""
    current = db.get(Deployment, site.current_deployment_id) if site.current_deployment_id else None
    snap = target.config_snapshot or {}
    now = site_config(site)
    changes: dict = {}
    if not current or current.image_tag != target.image_tag:
        changes["image"] = {"from": current.image_tag if current else None, "to": target.image_tag}
    for key in ("container_port", "health_check_path"):
        if snap.get(key) and snap[key] != now[key]:
            changes[key] = {"from": now[key], "to": snap[key]}
    warnings = []
    if "runtime_env" in snap:
        diff = env_diff(now["runtime_env"], snap["runtime_env"])
        if any(diff.values()):
            changes["env"] = {**diff, "restored": restore_env}
    else:
        warnings.append(f"v{target.version} predates config snapshots: only its image is restored; "
                        "env vars and settings stay as they are now.")
    if site.source_type == "git_repo" and site.auto_deploy:
        warnings.append("Auto-deploy is on: the next git push to the followed branch deploys forward again.")
    elif site.source_type == "git_repo":
        warnings.append("A later rebuild builds the branch's latest commit again, not this release.")
    if target.source_ref and target.source_ref.startswith("upload:"):
        changes["source"] = {"from": site.source_url, "to": target.source_ref}
    return {
        "current": _brief(current),
        "target": _brief(target),
        "changes": changes,
        "warnings": warnings,
    }


def _brief(d: Deployment | None) -> dict | None:
    if not d:
        return None
    return {
        "deployment_id": str(d.id),
        "version": d.version,
        "image": d.image_tag,
        "status": d.status,
        "trigger": d.trigger,
        "deployed_at": d.deployed_at.isoformat() if d.deployed_at else None,
    }


def image_availability(client, image_tag: str | None) -> str:
    """'local' (on this engine), 'registry' (can be pulled) or 'missing'."""
    if not image_tag:
        return "missing"
    try:
        client.images.get(image_tag)
        return "local"
    except Exception:
        pass
    first = image_tag.split("/", 1)[0]
    if "/" in image_tag and ("." in first or ":" in first or first == "localhost"):
        return "registry"
    if "@sha256:" in image_tag or "/" in image_tag:
        return "registry"  # Docker Hub
    return "missing"


def mark_live(db, site, deployment) -> None:
    """Make `deployment` the site's one live release; the release it replaces
    becomes "rolled_back" (shown as "previous") and stays a rollback target."""
    (
        db.query(Deployment)
        .filter(Deployment.site_id == site.id, Deployment.status == "live",
                Deployment.id != deployment.id)
        .update({"status": "rolled_back"}, synchronize_session=False)
    )
    deployment.status = "live"
