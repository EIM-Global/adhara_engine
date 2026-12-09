"""
Release retention — clean up the images (and uploaded sources) of old releases.

Every release keeps its image so it can be rolled back to; without a limit the
engine's disk only grows. A retention policy decides which releases stay
rollback-able. The rest are "cleaned up": their image is removed from this
engine (and from the engine's own registry), their uploaded source is deleted
if nothing else uses it, and the release is marked pruned — its history row,
logs and config snapshot stay.

Policy (platform default, each key overridable per site):

  enabled            run the cleanup at all
  keep_last          the newest N releases                       (always >= 1)
  keep_within_days   every release from the last N days          (0 = off)
  keep_daily         the newest release of each of the last N days that had one
  keep_weekly        ... of each of the last N weeks (ISO weeks) that had one
  keep_monthly       ... of each of the last N months that had one
  max_age_days       releases older than this are not kept by the time or
                     spacing rules (keep_last, pinned and live still apply)

A release is kept if any rule keeps it. The live release, pinned releases and
releases still being deployed are always kept. Failed releases never are.
Days, weeks and months are UTC. Only releases that ran (live / previous) count.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

import httpx
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.deployment import Deployment
from app.models.platform_setting import PlatformSetting
from app.models.site import Site
from app.models.source_upload import SourceUpload

logger = logging.getLogger(__name__)

PLATFORM_KEY = "retention_policy"

DEFAULTS: dict = {
    "enabled": True,
    "keep_last": 10,
    "keep_within_days": 0,
    "keep_daily": 7,
    "keep_weekly": 4,
    "keep_monthly": 3,
    "max_age_days": 0,
}
LIMITS: dict[str, tuple[int, int]] = {
    "keep_last": (1, 1000),
    "keep_within_days": (0, 3650),
    "keep_daily": (0, 3650),
    "keep_weekly": (0, 520),
    "keep_monthly": (0, 120),
    "max_age_days": (0, 3650),
}
IN_PROGRESS = ("queued", "building", "pushing", "deploying")
RAN = ("live", "rolled_back")


# ── Policy ───────────────────────────────────────────────────


def validate(values: dict) -> dict:
    """Check a (partial) policy. Returns it cleaned; raises ValueError."""
    if not isinstance(values, dict):
        raise ValueError("Policy must be an object")
    out: dict = {}
    for key, value in values.items():
        if key not in DEFAULTS:
            raise ValueError(f"Unknown policy setting '{key}' (expected one of: {', '.join(DEFAULTS)})")
        if key == "enabled":
            if not isinstance(value, bool):
                raise ValueError("enabled must be true or false")
            out[key] = value
            continue
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(f"{key} must be a whole number")
        lo, hi = LIMITS[key]
        if not lo <= value <= hi:
            raise ValueError(f"{key} must be between {lo} and {hi}")
        out[key] = value
    return out


def platform_overrides(db: Session) -> dict:
    row = db.get(PlatformSetting, PLATFORM_KEY)
    if not row:
        return {}
    try:
        return validate(json.loads(row.value))
    except (ValueError, TypeError):
        logger.warning("Ignoring invalid stored retention policy")
        return {}


def platform_policy(db: Session) -> dict:
    return {**DEFAULTS, **platform_overrides(db)}


def save_platform_policy(db: Session, values: dict, *, replace: bool = False) -> dict:
    merged = validate(values) if replace else {**platform_overrides(db), **validate(values)}
    row = db.get(PlatformSetting, PLATFORM_KEY)
    if row:
        row.value = json.dumps(merged)
    else:
        db.add(PlatformSetting(key=PLATFORM_KEY, value=json.dumps(merged)))
    db.commit()
    return {**DEFAULTS, **merged}


def site_overrides(site: Site) -> dict:
    try:
        return validate(site.retention_policy or {})
    except ValueError:
        return {}


def effective_policy(db: Session, site: Site) -> tuple[dict, dict]:
    """(policy, where each value comes from: 'site' | 'platform' | 'default')."""
    platform = platform_overrides(db)
    own = site_overrides(site)
    policy, sources = {}, {}
    for key, default in DEFAULTS.items():
        if key in own:
            policy[key], sources[key] = own[key], "site"
        elif key in platform:
            policy[key], sources[key] = platform[key], "platform"
        else:
            policy[key], sources[key] = default, "default"
    return policy, sources


# ── Planning (pure) ──────────────────────────────────────────


@dataclass
class Decision:
    release: Deployment
    keep: bool
    reasons: list[str] = field(default_factory=list)

    @property
    def to_clean(self) -> bool:
        """Has something to remove and the policy says it goes."""
        r = self.release
        return not self.keep and r.pruned_at is None and bool(r.image_tag)


def _when(d: Deployment) -> datetime:
    t = d.deployed_at or d.created_at or datetime.now(timezone.utc)
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def plan(releases: list[Deployment], live_id, policy: dict, now: datetime | None = None) -> list[Decision]:
    """Decide, newest first, which releases the policy keeps and why."""
    now = now or datetime.now(timezone.utc)
    ordered = sorted(releases, key=lambda d: d.version, reverse=True)
    decisions = {d.id: Decision(d, keep=False) for d in ordered}

    for d in ordered:
        dec = decisions[d.id]
        if d.pruned_at is not None:
            dec.reasons.append("cleaned up")
        elif d.id == live_id:
            dec.keep = True
            dec.reasons.append("live")
        elif d.status in IN_PROGRESS:
            dec.keep = True
            dec.reasons.append("deploying")
        elif d.status == "failed":
            dec.reasons.append("failed")
        if getattr(d, "pinned", False) and d.pruned_at is None:
            dec.keep = True
            dec.reasons.append("pinned")
        if not d.image_tag and d.pruned_at is None and not dec.keep:
            dec.reasons.append("nothing stored")  # no image: nothing to keep or clean

    if not policy.get("enabled", True):
        for dec in decisions.values():
            if dec.release.pruned_at is None and not dec.keep and dec.release.image_tag:
                dec.keep = True
                dec.reasons.append("cleanup off")
        return [decisions[d.id] for d in ordered]

    candidates = [d for d in ordered
                  if d.pruned_at is None and (d.status in RAN or d.id == live_id) and d.image_tag]
    max_age = policy.get("max_age_days") or 0

    def too_old(d: Deployment) -> bool:
        return bool(max_age) and now - _when(d) > timedelta(days=max_age)

    def keep(d: Deployment, reason: str) -> None:
        dec = decisions[d.id]
        dec.keep = True
        if reason not in dec.reasons:
            dec.reasons.append(reason)

    for d in candidates[: policy.get("keep_last") or 0]:
        keep(d, f"last {policy['keep_last']}")

    within = policy.get("keep_within_days") or 0
    if within:
        for d in candidates:
            if now - _when(d) <= timedelta(days=within) and not too_old(d):
                keep(d, f"last {within} days")

    buckets = (
        ("keep_daily", "daily", lambda t: t.strftime("%Y-%m-%d")),
        ("keep_weekly", "weekly", lambda t: "%d-W%02d" % t.isocalendar()[:2]),
        ("keep_monthly", "monthly", lambda t: t.strftime("%Y-%m")),
    )
    for key, label, bucket_of in buckets:
        limit = policy.get(key) or 0
        seen: set[str] = set()
        for d in candidates:
            if len(seen) >= limit:
                break
            b = bucket_of(_when(d).astimezone(timezone.utc))
            if b in seen:
                continue
            seen.add(b)
            if not too_old(d):
                keep(d, label)

    for d in candidates:
        dec = decisions[d.id]
        if not dec.keep:
            dec.reasons.append(f"older than {max_age} days" if too_old(d) else "outside policy")
    return [decisions[d.id] for d in ordered]


def site_plan(db: Session, site: Site, now: datetime | None = None) -> tuple[dict, list[Decision]]:
    policy, _ = effective_policy(db, site)
    rows = db.query(Deployment).filter(Deployment.site_id == site.id).all()
    return policy, plan(rows, site.current_deployment_id, policy, now)


# ── Applying ─────────────────────────────────────────────────


def _docker():
    try:
        import docker
        return docker.from_env()
    except Exception:
        return None


def _image_id(client, ref: str | None) -> str | None:
    if not client or not ref:
        return None
    try:
        return client.images.get(ref).id
    except Exception:
        return None


def _engine_registries() -> set[str]:
    from app.core import hostnames

    hosts = {"localhost:5000", "registry:5000"}
    for h in (os.environ.get("ADHARA_PIPELINE_REGISTRY"), hostnames.registry_host()):
        if h:
            hosts.add(h.split("/", 1)[0])
    return hosts


def _split_registry_ref(ref: str) -> tuple[str, str, str] | None:
    """'host/repo@sha256:..' or 'host/repo:tag' on the engine's registry -> (host, repo, reference)."""
    host, _, rest = ref.partition("/")
    if not rest or host not in _engine_registries():
        return None
    if "@" in rest:
        repo, digest = rest.split("@", 1)
        return host, repo, digest
    repo, _, tag = rest.rpartition(":")
    return (host, repo, tag) if repo else (host, rest, "latest")


class _Registry:
    """Deletes manifests from the engine's own registry (best effort)."""

    ACCEPT = ", ".join((
        "application/vnd.docker.distribution.manifest.v2+json",
        "application/vnd.oci.image.manifest.v1+json",
        "application/vnd.oci.image.index.v1+json",
        "application/vnd.docker.distribution.manifest.list.v2+json",
    ))

    def __init__(self) -> None:
        auth = None
        if settings.registry_username:
            auth = (settings.registry_username, settings.registry_password)
        self.base = settings.registry_api_url.rstrip("/")
        self.client = httpx.Client(timeout=10, auth=auth, trust_env=False)
        self.deleted = 0
        self.unavailable: str | None = None
        self._digests: dict[tuple[str, str], str | None] = {}

    def digest(self, repo: str, reference: str) -> str | None:
        if reference.startswith("sha256:"):
            return reference
        if (repo, reference) not in self._digests:
            self._digests[(repo, reference)] = self._head(repo, reference)
        return self._digests[(repo, reference)]

    def _head(self, repo: str, reference: str) -> str | None:
        r = self.client.head(f"{self.base}/v2/{repo}/manifests/{reference}", headers={"Accept": self.ACCEPT})
        if r.status_code == 404:
            return None
        r.raise_for_status()
        return r.headers.get("Docker-Content-Digest")

    def delete(self, repo: str, digest: str) -> bool:
        r = self.client.delete(f"{self.base}/v2/{repo}/manifests/{digest}")
        if r.status_code in (202, 404):
            self.deleted += r.status_code == 202
            return r.status_code == 202
        r.raise_for_status()
        return False

    def close(self) -> None:
        self.client.close()


def _protected_refs(db: Session, excluding: set[uuid.UUID]) -> set[str]:
    """Images that releases (of any site) staying rollback-able still need."""
    q = db.query(Deployment.image_tag).filter(
        Deployment.pruned_at.is_(None), Deployment.image_tag.isnot(None))
    if excluding:
        q = q.filter(~Deployment.id.in_(excluding))
    return {r.image_tag for r in q.all()}


def _remove_images(db: Session, targets: list[Deployment], dry_run: bool) -> tuple[dict, list[str], bool]:
    """Remove the images of `targets` that nothing else uses.

    Returns ({deployment id: {"removed": bool, "bytes": int, "note": str}}, errors, registry_deleted)."""
    client = _docker()
    result: dict = {d.id: {"removed": False, "bytes": 0, "note": ""} for d in targets}
    errors: list[str] = []
    protected = _protected_refs(db, {d.id for d in targets})

    protected_ids: set[str] = set()
    if client:
        for ref in protected:
            iid = _image_id(client, ref)
            if iid:
                protected_ids.add(iid)
        try:
            for c in client.containers.list(all=True):
                protected_ids.add(c.attrs.get("Image") or "")
        except Exception as e:
            errors.append(f"Could not list containers, nothing removed: {e}")
            for info in result.values():  # don't risk removing an image in use
                info["failed"] = True
            return result, errors, False

    registry = _Registry()
    registry_deleted = False
    handled_ids: set[str] = set()
    try:
        for d in targets:
            info = result[d.id]
            ref = d.image_tag
            if ref in protected:
                info["note"] = "image still used by a kept release"
                continue
            # Local copy on this engine
            iid = _image_id(client, ref)
            if iid and iid in protected_ids:
                info["note"] = "image still used by a kept release or container"
            elif iid and iid in handled_ids:
                info["removed"] = True
            elif iid:
                try:
                    info["bytes"] = int(client.images.get(iid).attrs.get("Size") or 0)
                    if not dry_run:
                        client.images.remove(iid, force=True, noprune=False)
                    info["removed"] = True
                    handled_ids.add(iid)
                except Exception as e:
                    info["failed"] = True
                    errors.append(f"v{d.version}: could not remove image {ref}: {e}")
            # Copy in the engine's own registry
            parts = _split_registry_ref(ref)
            if parts and registry.unavailable:
                info["note"] = (info["note"] + "; " if info["note"] else "") + "registry copy kept"
            elif parts:
                _, repo, reference = parts
                try:
                    digest = registry.digest(repo, reference)
                    keep = digest and any(
                        (p := _split_registry_ref(r)) and p[1] == repo and registry.digest(repo, p[2]) == digest
                        for r in protected
                    )
                    if digest and not keep:
                        if dry_run or registry.delete(repo, digest):
                            info["removed"] = True
                            registry_deleted = registry_deleted or not dry_run
                except httpx.TransportError as e:
                    registry.unavailable = str(e) or type(e).__name__
                    errors.append(f"Engine registry not reachable at {registry.base}; "
                                  f"registry copies were kept ({registry.unavailable})")
                except Exception as e:
                    errors.append(f"v{d.version}: registry cleanup skipped for {ref}: {e}")
            if not iid and not parts and not info["note"]:
                info["note"] = "no local copy"
    finally:
        registry.close()
    return result, errors, registry_deleted


def _remove_sources(db: Session, site: Site, targets: list[Deployment], dry_run: bool) -> int:
    from app.services.source_uploads import parse_ref

    ids = {parse_ref(d.source_ref) for d in targets} - {None}
    if not ids:
        return 0
    target_ids = {d.id for d in targets}
    still_used = {
        parse_ref(r.source_ref)
        for r in db.query(Deployment.id, Deployment.source_ref).filter(
            Deployment.site_id == site.id, Deployment.pruned_at.is_(None)).all()
        if r.id not in target_ids
    }
    still_used.add(parse_ref(site.source_url))
    gone = ids - still_used
    if gone and not dry_run:
        db.query(SourceUpload).filter(SourceUpload.id.in_(gone)).delete(synchronize_session=False)
    return len(gone)


def describe(decisions: list[Decision]) -> list[dict]:
    return [
        {"version": dec.release.version, "keep": dec.keep, "reasons": dec.reasons,
         "will_clean": dec.to_clean, "image": dec.release.image_tag}
        for dec in decisions
    ]


def apply_site(db: Session, site: Site, *, dry_run: bool = False, now: datetime | None = None) -> dict:
    """Clean up one site's releases per its policy. Synchronous (Docker + DB)."""
    now = now or datetime.now(timezone.utc)
    policy, decisions = site_plan(db, site, now)
    targets = [dec.release for dec in decisions if dec.to_clean]
    if targets and not dry_run and _docker() is None:
        return {"site_id": str(site.id), "site": site.slug, "dry_run": dry_run, "policy": policy,
                "kept": sum(1 for dec in decisions if dec.keep), "cleaned": [], "sources_removed": 0,
                "bytes_freed": 0, "registry_deleted": False,
                "errors": ["Docker is not reachable; nothing was cleaned up"]}
    images, errors, registry_deleted = _remove_images(db, targets, dry_run) if targets else ({}, [], False)
    # A release whose image could not be removed stays as it is and is retried next run.
    targets = [d for d in targets if not images.get(d.id, {}).get("failed")]
    sources = _remove_sources(db, site, targets, dry_run)
    cleaned = []
    for d in targets:
        info = images.get(d.id, {})
        if not dry_run:
            d.pruned_at = now
        cleaned.append({"version": d.version, "image": d.image_tag, **{k: info.get(k) for k in ("removed", "bytes", "note")},
                        "reasons": next(dec.reasons for dec in decisions if dec.release.id == d.id)})
    if not dry_run:
        db.commit()
    return {
        "site_id": str(site.id),
        "site": site.slug,
        "dry_run": dry_run,
        "policy": policy,
        "kept": sum(1 for dec in decisions if dec.keep),
        "cleaned": cleaned,
        "sources_removed": sources,
        "bytes_freed": sum(c.get("bytes") or 0 for c in cleaned),
        "registry_deleted": registry_deleted,
        "errors": errors,
    }


def garbage_collect_registry(db: Session) -> str:
    """Free the disk behind deleted registry manifests. Skipped while pipelines run,
    since a push during garbage collection can lose layers."""
    from app.models.pipeline import PipelineRun

    busy = db.query(PipelineRun).filter(PipelineRun.status.in_(("pending", "running"))).count()
    if busy:
        return f"skipped: {busy} pipeline(s) running"
    client = _docker()
    if not client:
        return "skipped: Docker not reachable"
    try:
        found = client.containers.list(filters={"label": "com.docker.compose.service=registry"})
        if not found:
            return "skipped: registry container not found"
        code, out = found[0].exec_run(["registry", "garbage-collect", "/etc/docker/registry/config.yml"])
        tail = (out or b"").decode(errors="replace").strip().splitlines()[-1:] or [""]
        return "done" if code == 0 else f"failed (exit {code}): {tail[0]}"
    except Exception as e:
        return f"failed: {e}"


def apply_all(db: Session, *, dry_run: bool = False) -> dict:
    sites = db.query(Site).all()
    reports, gc = [], None
    for site in sites:
        try:
            r = apply_site(db, site, dry_run=dry_run)
        except Exception as e:  # one broken site must not stop the rest
            db.rollback()
            logger.exception("Retention failed for site %s", site.slug)
            r = {"site_id": str(site.id), "site": site.slug, "errors": [str(e)], "cleaned": [], "bytes_freed": 0}
        if r.get("cleaned") or r.get("errors"):
            reports.append(r)
    if not dry_run and any(r.get("registry_deleted") for r in reports):
        gc = garbage_collect_registry(db)
    return {
        "dry_run": dry_run,
        "sites_checked": len(sites),
        "releases_cleaned": sum(len(r["cleaned"]) for r in reports),
        "bytes_freed": sum(r.get("bytes_freed") or 0 for r in reports),
        "registry_gc": gc,
        "sites": reports,
    }


async def apply_site_async(db: Session, site: Site, *, dry_run: bool = False) -> dict:
    return await asyncio.to_thread(apply_site, db, site, dry_run=dry_run)
