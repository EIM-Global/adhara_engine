"""Public hostnames and URLs of sites, and the engine-wide settings behind them.

Each setting comes from a platform_settings row (set from the web UI's setup
page or PATCH /api/v1/platform/config) if there is one, else from the
environment (.env). Rows are cached for a few seconds so the API and the
worker — separate processes — agree soon after a change without a DB query
per hostname.
"""

from __future__ import annotations

import logging
import threading
import time

from app.core.config import settings

logger = logging.getLogger(__name__)

# setting -> type (each is also an attribute of app.core.config.settings)
KEYS = {
    "platform_domain": str,
    "sites_https": bool,
    "engine_public_ip": str,
    "registry_host": str,
}

_CACHE_TTL = 5.0
_cache: dict[str, str] | None = None
_cache_at = 0.0
_lock = threading.Lock()


def _load_overrides() -> dict[str, str]:
    from app.core.database import SessionLocal
    from app.models.platform_setting import PlatformSetting

    db = SessionLocal()
    try:
        return {r.key: r.value for r in db.query(PlatformSetting).all() if r.key in KEYS}
    finally:
        db.close()


def overrides() -> dict[str, str]:
    """Saved settings (cached). On a DB error, fall back to the environment."""
    global _cache, _cache_at
    with _lock:
        if _cache is not None and time.monotonic() - _cache_at < _CACHE_TTL:
            return _cache
    try:
        data = _load_overrides()
    except Exception as e:  # table missing (pre-migration) or DB down
        logger.debug("platform_settings unavailable: %s", e)
        data = {}
    with _lock:
        _cache, _cache_at = data, time.monotonic()
    return data


def invalidate() -> None:
    global _cache
    with _lock:
        _cache = None


def _parse_bool(value: str) -> bool:
    return value.strip().lower() in {"1", "true", "yes", "on"}


def get(key: str):
    """Effective value of a setting: saved override, else environment."""
    saved = overrides().get(key)
    if saved is not None:
        return _parse_bool(saved) if KEYS[key] is bool else saved
    return getattr(settings, key)


def source(key: str) -> str:
    """'saved' when the web UI/API set it, else 'env'."""
    return "saved" if key in overrides() else "env"


def platform_domain() -> str:
    return (get("platform_domain") or "localhost").strip().strip(".").lower()


def public_ip() -> str:
    return (get("engine_public_ip") or "").strip()


def registry_host() -> str:
    return (get("registry_host") or "").strip()


def site_hostname(site_slug: str, workspace_slug: str, tenant_slug: str) -> str:
    return f"{site_slug}.{workspace_slug}.{tenant_slug}.{platform_domain()}"


def https_enabled() -> bool:
    return bool(get("sites_https")) and platform_domain() != "localhost"


def site_url(site_slug: str, workspace_slug: str, tenant_slug: str) -> str:
    scheme = "https" if https_enabled() else "http"
    return f"{scheme}://{site_hostname(site_slug, workspace_slug, tenant_slug)}"
