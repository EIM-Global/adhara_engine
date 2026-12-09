"""Public hostnames and URLs of sites."""

from app.core.config import settings


def platform_domain() -> str:
    return (settings.platform_domain or "localhost").strip().strip(".").lower()


def site_hostname(site_slug: str, workspace_slug: str, tenant_slug: str) -> str:
    return f"{site_slug}.{workspace_slug}.{tenant_slug}.{platform_domain()}"


def https_enabled() -> bool:
    return bool(settings.sites_https) and platform_domain() != "localhost"


def site_url(site_slug: str, workspace_slug: str, tenant_slug: str) -> str:
    scheme = "https" if https_enabled() else "http"
    return f"{scheme}://{site_hostname(site_slug, workspace_slug, tenant_slug)}"
