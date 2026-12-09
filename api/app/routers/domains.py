"""
Custom domain management for sites.

Each site automatically gets a platform subdomain:
  {slug}.{workspace_slug}.{tenant_slug}.adharaengine.com

Users can also add custom domains. For each custom domain, the API
returns the DNS records the user must configure at their registrar
(GoDaddy, Cloudflare, Namecheap, etc.):

  1. CNAME record: custom.domain -> platform subdomain
  2. TXT record:   _adhara-verify.custom.domain -> verification token

Verification checks that the domain resolves to the engine's IP.
"""

import hashlib
import re
import socket
import uuid

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.auth import require_auth
from app.core.authorize import authorize
from app.core import hostnames
from app.core.config import settings
from app.core.database import get_db
from app.core.permissions import Permission
from app.models.site import Site
from app.models.workspace import Workspace
from app.models.tenant import Tenant
from app.services import container_manager

router = APIRouter(tags=["domains"])



# ── Schemas ────────────────────────────────────────────────────────────


class DNSRecord(BaseModel):
    type: str          # "CNAME", "A", "TXT"
    name: str          # Host/record name
    value: str         # Target value
    purpose: str       # Human-readable explanation


class DomainAdd(BaseModel):
    domain: str = Field(..., min_length=3, max_length=255)


class DomainResponse(BaseModel):
    domain: str
    is_platform: bool = False
    verified: bool = False
    dns_records: list[DNSRecord] = []
    verification_token: str | None = None
    url: str | None = None
    # True when routing was re-applied to the running container (add/remove).
    applied: bool | None = None
    note: str | None = None


# ── Helpers ────────────────────────────────────────────────────────────


def _get_platform_subdomain(site: Site, db: Session) -> str:
    """Build the platform subdomain for a site: slug.workspace.tenant.adharaengine.com"""
    workspace = db.query(Workspace).filter(Workspace.id == site.workspace_id).first()
    tenant = db.query(Tenant).filter(Tenant.id == site.tenant_id).first()
    ws_slug = workspace.slug if workspace else "default"
    t_slug = tenant.slug if tenant else "default"
    return hostnames.site_hostname(site.slug, ws_slug, t_slug)


def _verification_token(site_id: uuid.UUID, domain: str) -> str:
    """Generate a deterministic verification token for a domain+site pair."""
    raw = f"{site_id}:{domain}"
    return f"adhara-verify={hashlib.sha256(raw.encode()).hexdigest()[:32]}"


def _is_apex_domain(domain: str) -> bool:
    """Check if this looks like a root/apex domain (e.g., example.com vs www.example.com)."""
    parts = domain.rstrip(".").split(".")
    # Two parts = apex (example.com), three+ with common TLD = could be apex (example.co.uk)
    # Simple heuristic: if there are exactly 2 parts, it's apex
    return len(parts) <= 2


def _build_dns_records(domain: str, platform_subdomain: str, site_id: uuid.UUID) -> list[DNSRecord]:
    """Return the DNS records the user needs to add at their registrar.

    For apex domains (example.com): recommend A record (CNAME not allowed on apex per RFC).
    For subdomains (www.example.com): recommend CNAME (simpler, follows IP changes).
    Always include both options so the user can choose.
    """
    is_apex = _is_apex_domain(domain)
    records: list[DNSRecord] = []
    ip = settings.engine_public_ip or "<engine public IP>"
    # A CNAME to the platform hostname only helps if that name resolves publicly.
    if hostnames.platform_domain() == "localhost":
        records.append(DNSRecord(
            type="A", name=domain, value=ip,
            purpose="Points the domain at the engine server",
        ))
        records.append(DNSRecord(
            type="TXT", name=f"_adhara-verify.{domain}", value=_verification_token(site_id, domain),
            purpose="Optional \u2014 proves domain ownership",
        ))
        return records

    if is_apex:
        # A record first (recommended for apex)
        records.append(DNSRecord(
            type="A",
            name=domain,
            value=ip,
            purpose="Recommended for root domains \u2014 points to engine IP",
        ))
        records.append(DNSRecord(
            type="CNAME",
            name=domain,
            value=f"{platform_subdomain}.",
            purpose="Alternative (some providers support CNAME flattening for apex)",
        ))
    else:
        # CNAME first (recommended for subdomains)
        records.append(DNSRecord(
            type="CNAME",
            name=domain,
            value=f"{platform_subdomain}.",
            purpose="Recommended for subdomains \u2014 auto-follows IP changes",
        ))
        records.append(DNSRecord(
            type="A",
            name=domain,
            value=ip,
            purpose="Alternative \u2014 use if CNAME isn't supported",
        ))

    # TXT record for verification (always required)
    records.append(DNSRecord(
        type="TXT",
        name=f"_adhara-verify.{domain}",
        value=_verification_token(site_id, domain),
        purpose="Required \u2014 proves domain ownership",
    ))

    return records


def _check_domain_verified(domain: str) -> bool:
    """DNS check: the domain resolves — to this engine's IP when ENGINE_PUBLIC_IP is set."""
    try:
        result = socket.getaddrinfo(domain, None)
    except (socket.gaierror, UnicodeError):
        return False
    if not result:
        return False
    if settings.engine_public_ip:
        return settings.engine_public_ip in {r[4][0] for r in result}
    return True


_DOMAIN_RE = re.compile(r"^(?=.{3,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")


async def _apply_routing(db: Session, site: Site) -> tuple[bool, str | None]:
    """Restart a running site from its current image so Traefik picks up the new hosts."""
    if site.status != "running" or not site.current_deployment_id:
        return False, "Site is not running; the domain applies on its next deploy."
    try:
        await container_manager.restart_site(db, str(site.id))
        return True, None
    except Exception as e:  # routing will still apply on the next deploy
        return False, f"Saved, but re-applying routing failed: {e}. Restart the site."


# ── Endpoints ──────────────────────────────────────────────────────────


@router.get("/api/v1/sites/{site_id}/domains", response_model=list[DomainResponse])
async def list_domains(
    site_id: uuid.UUID,
    db: Session = Depends(get_db),
    user: dict = Depends(require_auth),
):
    """List all domains for a site — platform subdomain + custom domains."""
    await authorize(user, Permission.SITE_VIEW, "site", site_id, db)
    site = db.query(Site).filter(Site.id == site_id).first()
    if not site:
        raise HTTPException(status_code=404, detail="Site not found")

    platform_subdomain = _get_platform_subdomain(site, db)

    result: list[DomainResponse] = []

    # 1. Platform subdomain (always first, always verified)
    result.append(DomainResponse(
        domain=platform_subdomain,
        is_platform=True,
        verified=True,
        dns_records=[],
        url=f"{'https' if hostnames.https_enabled() else 'http'}://{platform_subdomain}",
    ))

    # 2. Custom domains with DNS instructions
    for d in (site.custom_domains or []):
        verified = _check_domain_verified(d)
        result.append(DomainResponse(
            domain=d,
            is_platform=False,
            verified=verified,
            dns_records=_build_dns_records(d, platform_subdomain, site.id),
            verification_token=_verification_token(site.id, d),
        ))

    return result


@router.post("/api/v1/sites/{site_id}/domains", response_model=DomainResponse, status_code=201)
async def add_domain(
    site_id: uuid.UUID,
    data: DomainAdd,
    db: Session = Depends(get_db),
    user: dict = Depends(require_auth),
):
    """Add a custom domain to a site. Returns DNS records to configure."""
    await authorize(user, Permission.SITE_UPDATE, "site", site_id, db)
    site = db.query(Site).filter(Site.id == site_id).first()
    if not site:
        raise HTTPException(status_code=404, detail="Site not found")

    domain = data.domain.strip().rstrip(".").lower()
    if not _DOMAIN_RE.match(domain):
        raise HTTPException(status_code=422, detail=f"'{data.domain}' is not a valid domain name")
    if domain.endswith(".localhost") or domain == hostnames.platform_domain() \
            or domain.endswith("." + hostnames.platform_domain()):
        raise HTTPException(status_code=422,
                            detail="That name is already served by the engine's platform domain")
    taken = db.query(Site).filter(Site.id != site.id, Site.custom_domains.isnot(None)).all()
    if any(domain in (s.custom_domains or []) for s in taken):
        raise HTTPException(status_code=409, detail=f"Domain '{domain}' is used by another site")

    domains = list(site.custom_domains or [])
    if domain in domains:
        raise HTTPException(status_code=409, detail=f"Domain '{domain}' already added")

    domains.append(domain)
    site.custom_domains = domains
    db.commit()

    applied, note = await _apply_routing(db, site)
    platform_subdomain = _get_platform_subdomain(site, db)

    return DomainResponse(
        domain=domain,
        is_platform=False,
        verified=_check_domain_verified(domain),
        dns_records=_build_dns_records(domain, platform_subdomain, site.id),
        verification_token=_verification_token(site.id, domain),
        url=f"https://{domain}",
        applied=applied,
        note=note,
    )


@router.delete("/api/v1/sites/{site_id}/domains/{domain}", status_code=200)
async def remove_domain(
    site_id: uuid.UUID,
    domain: str,
    db: Session = Depends(get_db),
    user: dict = Depends(require_auth),
):
    """Remove a custom domain from a site."""
    await authorize(user, Permission.SITE_UPDATE, "site", site_id, db)
    site = db.query(Site).filter(Site.id == site_id).first()
    if not site:
        raise HTTPException(status_code=404, detail="Site not found")

    domains = list(site.custom_domains or [])
    if domain not in domains:
        raise HTTPException(status_code=404, detail=f"Domain '{domain}' not found on this site")

    domains.remove(domain)
    site.custom_domains = domains
    db.commit()

    applied, note = await _apply_routing(db, site)
    return {"removed": domain, "remaining": domains, "applied": applied, "note": note}


@router.post("/api/v1/sites/{site_id}/domains/{domain}/verify", response_model=DomainResponse)
async def verify_domain(
    site_id: uuid.UUID,
    domain: str,
    db: Session = Depends(get_db),
    user: dict = Depends(require_auth),
):
    """Check DNS propagation for a custom domain."""
    await authorize(user, Permission.SITE_VIEW, "site", site_id, db)
    site = db.query(Site).filter(Site.id == site_id).first()
    if not site:
        raise HTTPException(status_code=404, detail="Site not found")

    domains = site.custom_domains or []
    if domain not in domains:
        raise HTTPException(status_code=404, detail=f"Domain '{domain}' not found on this site")

    verified = _check_domain_verified(domain)
    platform_subdomain = _get_platform_subdomain(site, db)

    return DomainResponse(
        domain=domain,
        is_platform=False,
        verified=verified,
        dns_records=_build_dns_records(domain, platform_subdomain, site.id),
        verification_token=_verification_token(site.id, domain),
    )
