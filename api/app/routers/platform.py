"""
Platform admin endpoints.

Endpoints:
  GET  /api/v1/platform/build-drivers   — list available build drivers
  GET  /api/v1/platform/scan-drivers    — list available scan drivers
  GET  /api/v1/platform/config          — get platform configuration
  PATCH /api/v1/platform/config         — update platform configuration (saved)
  GET  /api/v1/platform/dns-check       — does *.domain resolve to this engine?
  POST /api/v1/platform/apply-routing   — restart running sites with current settings
"""

import asyncio
import ipaddress
import logging
import os
import re
import secrets
import socket

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core import hostnames
from app.core.auth import require_auth
from app.core.authorize import authorize
from app.core.database import get_db
from app.core.permissions import Permission
from app.models.platform_setting import PlatformSetting
from app.models.site import Site
from app.services.build_drivers import DRIVERS as BUILD_DRIVERS, DEFAULT_DRIVER
from app.services.scan_drivers import SCANNERS, DEFAULT_SCANNER

router = APIRouter(tags=["platform"])
logger = logging.getLogger(__name__)


# ── Driver metadata ─────────────────────────────────────────────

DRIVER_META: dict[str, dict] = {
    "local_docker": {
        "description": "Builds images using the local Docker daemon (docker build). Default driver — works out of the box.",
        "required_env": [],
        "setup_hint": "Requires Docker to be running on the host.",
    },
    "local_buildkit": {
        "description": "Uses Docker BuildKit for advanced layer caching and multi-stage builds (docker buildx build).",
        "required_env": [],
        "setup_hint": "Requires Docker 18.09+ with buildx plugin. Run: docker buildx create --use",
    },
    "gcp_cloud_build": {
        "description": "Offloads builds to Google Cloud Build. Source is uploaded to GCS, built remotely, and pushed to Artifact Registry.",
        "required_env": ["GCP_PROJECT_ID", "GCP_REGION", "GCP_BUILD_STAGING_BUCKET", "GOOGLE_APPLICATION_CREDENTIALS"],
        "setup_hint": "Set env vars and mount a GCP service account JSON. Requires google-cloud-build and google-cloud-storage packages.",
    },
    "aws_codebuild": {
        "description": "Offloads builds to AWS CodeBuild. Source is uploaded to S3, built remotely, and pushed to ECR.",
        "required_env": ["AWS_REGION", "AWS_CODEBUILD_PROJECT", "AWS_ECR_REGISTRY", "AWS_BUILD_BUCKET"],
        "setup_hint": "Set env vars and configure AWS credentials (IAM role or access keys). Requires boto3 package.",
    },
}

SCAN_DRIVER_META: dict[str, dict] = {
    "semgrep": {
        "description": "Static analysis using Semgrep. Scans source code for security issues, bugs, and anti-patterns.",
        "required_env": [],
        "setup_hint": "Requires semgrep CLI to be installed. Run: pip install semgrep",
    },
}


async def _check_docker() -> bool:
    """Check if Docker daemon is accessible via the Docker SDK (socket)."""
    try:
        import docker
        client = docker.from_env()
        client.ping()
        return True
    except Exception:
        return False


async def _check_buildx() -> bool:
    """Check if Docker buildx is available via the Docker SDK.

    BuildKit is available if Docker API >= 1.39 and the server supports it.
    Since we can't easily check the buildx plugin from inside a container,
    we check that Docker is reachable and has a recent enough API version.
    """
    try:
        import docker
        client = docker.from_env()
        version = client.version()
        api_version = version.get("ApiVersion", "0.0")
        major, minor = api_version.split(".")[:2]
        # BuildKit requires API 1.39+
        return int(major) >= 1 and int(minor) >= 39
    except Exception:
        return False


async def _check_semgrep() -> bool:
    """Check if semgrep is available."""
    try:
        proc = await asyncio.create_subprocess_exec(
            "semgrep", "--version",
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        await proc.communicate()
        return proc.returncode == 0
    except FileNotFoundError:
        return False


async def _get_driver_status(name: str) -> str:
    """Return 'ready', 'not_configured', or 'unavailable' for a build driver."""
    meta = DRIVER_META.get(name, {})
    required = meta.get("required_env", [])

    # Check required env vars first
    missing = [v for v in required if not os.environ.get(v)]
    if missing:
        return "not_configured"

    # Check runtime availability
    if name == "local_docker":
        return "ready" if await _check_docker() else "unavailable"
    if name == "local_buildkit":
        if not await _check_docker():
            return "unavailable"
        return "ready" if await _check_buildx() else "unavailable"
    if name in ("gcp_cloud_build", "aws_codebuild"):
        # If env vars are set, assume configured (can't cheaply check cloud auth)
        return "ready"

    return "not_configured"


async def _get_scan_driver_status(name: str) -> str:
    """Return status for a scan driver."""
    if name == "semgrep":
        return "ready" if await _check_semgrep() else "unavailable"
    return "not_configured"


# ── Models ──────────────────────────────────────────────────────

class EnvVarStatus(BaseModel):
    name: str
    is_set: bool


class DriverInfo(BaseModel):
    name: str
    is_default: bool
    description: str
    status: str  # ready | not_configured | unavailable
    required_env: list[EnvVarStatus]
    setup_hint: str


@router.get(
    "/api/v1/platform/build-drivers",
    response_model=list[DriverInfo],
)
async def list_build_drivers(user: dict = Depends(require_auth)):
    """List available build drivers with status and configuration info."""
    statuses = await asyncio.gather(
        *[_get_driver_status(name) for name in BUILD_DRIVERS]
    )

    results = []
    for (name, _cls), status in zip(BUILD_DRIVERS.items(), statuses):
        meta = DRIVER_META.get(name, {})
        results.append(DriverInfo(
            name=name,
            is_default=(name == DEFAULT_DRIVER),
            description=meta.get("description", ""),
            status=status,
            required_env=[
                EnvVarStatus(name=v, is_set=bool(os.environ.get(v)))
                for v in meta.get("required_env", [])
            ],
            setup_hint=meta.get("setup_hint", ""),
        ))
    return results


@router.get(
    "/api/v1/platform/scan-drivers",
    response_model=list[DriverInfo],
)
async def list_scan_drivers(user: dict = Depends(require_auth)):
    """List available scan drivers with status."""
    statuses = await asyncio.gather(
        *[_get_scan_driver_status(name) for name in SCANNERS]
    )

    results = []
    for (name, _cls), status in zip(SCANNERS.items(), statuses):
        meta = SCAN_DRIVER_META.get(name, {})
        results.append(DriverInfo(
            name=name,
            is_default=(name == DEFAULT_SCANNER),
            description=meta.get("description", ""),
            status=status,
            required_env=[
                EnvVarStatus(name=v, is_set=bool(os.environ.get(v)))
                for v in meta.get("required_env", [])
            ],
            setup_hint=meta.get("setup_hint", ""),
        ))
    return results


# ── Platform Config ──────────────────────────────────────────────────
#
# Saved in the platform_settings table (overriding .env), so a change made in
# the web UI's setup page reaches the worker too and survives restarts.

_DOMAIN_RE = re.compile(r"^(?=.{1,253}$)([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)*"
                        r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")


class PlatformConfig(BaseModel):
    platform_domain: str
    engine_public_ip: str
    registry_host: str
    sites_https: bool
    site_hostname_pattern: str
    # where each value comes from: "saved" (UI/API) or "env" (.env file)
    sources: dict[str, str] = {}
    running_sites: int = 0


class PlatformConfigUpdate(BaseModel):
    platform_domain: str | None = None
    engine_public_ip: str | None = None
    registry_host: str | None = None
    sites_https: bool | None = None
    reset: list[str] | None = Field(None, description="Settings to drop back to their .env value")


def _resolve_registry_host() -> str:
    """Return the registry host for push/pull commands.

    If explicitly configured, use that. Otherwise derive from ADHARA_DOMAIN
    (HTTPS mode) or return empty string so the UI derives it from the
    browser's current hostname.
    """
    if hostnames.registry_host():
        return hostnames.registry_host()
    adhara_domain = os.environ.get("ADHARA_DOMAIN", "")
    if adhara_domain:
        return f"registry.{adhara_domain}"
    return ""


def _config(db: Session) -> PlatformConfig:
    domain = hostnames.platform_domain()
    return PlatformConfig(
        platform_domain=domain,
        engine_public_ip=hostnames.public_ip(),
        registry_host=_resolve_registry_host(),
        sites_https=hostnames.https_enabled(),
        site_hostname_pattern=f"{{site}}.{{workspace}}.{{tenant}}.{domain}",
        sources={k: hostnames.source(k) for k in hostnames.KEYS},
        running_sites=db.query(Site).filter(Site.status == "running").count(),
    )


def _clean(key: str, value) -> str:
    if key == "sites_https":
        return "true" if value else "false"
    value = str(value).strip().lower().strip(".")
    if key == "platform_domain":
        if not value:
            value = "localhost"
        if value != "localhost" and not _DOMAIN_RE.match(value):
            raise HTTPException(status_code=422, detail=f"'{value}' is not a valid domain")
    elif key == "engine_public_ip" and value:
        try:
            ipaddress.ip_address(value)
        except ValueError:
            raise HTTPException(status_code=422, detail=f"'{value}' is not an IP address")
    elif key == "registry_host" and value and not re.fullmatch(r"[a-z0-9.-]+(:\d+)?", value):
        raise HTTPException(status_code=422, detail=f"'{value}' is not a valid registry host")
    return value


@router.get("/api/v1/platform/config", response_model=PlatformConfig)
async def get_platform_config(user: dict = Depends(require_auth), db: Session = Depends(get_db)):
    """Get current platform configuration."""
    await authorize(user, Permission.PLATFORM_DASHBOARD, "platform", None, db)
    return _config(db)


@router.patch("/api/v1/platform/config", response_model=PlatformConfig)
async def update_platform_config(
    data: PlatformConfigUpdate,
    user: dict = Depends(require_auth),
    db: Session = Depends(get_db),
):
    """Update platform configuration (saved; overrides .env).

    New deploys and restarts use the new values; already-running sites keep
    their old hostnames until restarted (POST /platform/apply-routing).
    """
    await authorize(user, Permission.PLATFORM_SETTINGS, "platform", None, db)
    who = user.get("email") or user.get("sub")
    for key in data.reset or []:
        if key not in hostnames.KEYS:
            raise HTTPException(status_code=422, detail=f"Unknown setting '{key}'")
        db.query(PlatformSetting).filter(PlatformSetting.key == key).delete()
    for key in hostnames.KEYS:
        value = getattr(data, key)
        if value is None:
            continue
        row = db.get(PlatformSetting, key) or PlatformSetting(key=key)
        row.value = _clean(key, value)
        row.updated_by = who
        db.add(row)
    db.commit()
    hostnames.invalidate()
    return _config(db)


# ── DNS check ───────────────────────────────────────────────────────


def _resolve(name: str) -> list[str]:
    try:
        return sorted({r[4][0] for r in socket.getaddrinfo(name, None)})
    except (socket.gaierror, UnicodeError):
        return []


@router.get("/api/v1/platform/dns-check")
async def dns_check(
    domain: str | None = None,
    user: dict = Depends(require_auth),
    db: Session = Depends(get_db),
):
    """Check that site hostnames under a platform domain resolve to this engine.

    Resolves a random name under the domain (proves the wildcard record) and
    compares with the engine's public IP. Defaults to the current domain.
    """
    await authorize(user, Permission.PLATFORM_DASHBOARD, "platform", None, db)
    domain = _clean("platform_domain", domain or hostnames.platform_domain())
    if domain == "localhost":
        return {"domain": domain, "ok": True, "wildcard": True, "addresses": ["127.0.0.1"],
                "expected_ip": None,
                "message": "localhost: *.localhost resolves on this machine only."}
    probe = f"adhara-dns-check-{secrets.token_hex(4)}.{domain}"
    loop = asyncio.get_running_loop()
    addrs = await loop.run_in_executor(None, _resolve, probe)
    expected = hostnames.public_ip() or None
    magic = domain.endswith((".sslip.io", ".nip.io"))
    if not addrs and magic:
        ok, msg = False, (f"{domain} needs no DNS record (sslip.io maps it to the IP), but this "
                          "server couldn't resolve it — check its outbound DNS.")
    elif not addrs:
        ok, msg = False, (f"*.{domain} does not resolve. Create a wildcard DNS record: "
                          f"*.{domain}  A  {expected or '<engine public IP>'}")
    elif expected and expected not in addrs:
        ok, msg = False, (f"*.{domain} resolves to {', '.join(addrs)}, not this engine "
                          f"({expected}). Point the wildcard record at {expected}.")
    else:
        ok, msg = True, f"*.{domain} resolves to {', '.join(addrs)}."
    return {"domain": domain, "ok": ok, "wildcard": bool(addrs), "addresses": addrs,
            "expected_ip": expected, "message": msg}


# ── Re-apply routing ───────────────────────────────────────────────


async def _restart_running(site_ids: list[str]) -> None:
    from app.core.database import SessionLocal
    from app.services import container_manager

    for sid in site_ids:
        db = SessionLocal()
        try:
            await container_manager.restart_site(db, sid)
        except Exception as e:
            logger.warning("apply-routing: restarting %s failed: %s", sid, e)
        finally:
            db.close()


@router.post("/api/v1/platform/apply-routing", status_code=202)
async def apply_routing(user: dict = Depends(require_auth), db: Session = Depends(get_db)):
    """Restart every running site from its current image so it picks up the
    current platform domain / HTTPS settings. Runs in the background."""
    await authorize(user, Permission.PLATFORM_SETTINGS, "platform", None, db)
    ids = [str(s.id) for s in db.query(Site).filter(Site.status == "running").all()]
    task = asyncio.create_task(_restart_running(ids))
    _background.add(task)
    task.add_done_callback(_background.discard)
    return {"restarting": len(ids)}


_background: set[asyncio.Task] = set()
