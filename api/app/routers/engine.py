"""Engine discovery: what this engine is and who the caller is.

    GET /api/v1/engine/info   public — version, site hostname pattern, features
    GET /api/v1/me            the authenticated identity, token scopes, memberships

Clients (CLI setup wizard, MCP server, AI agents) use these to build correct
site URLs and to see what a token can do before trying.
"""

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.core import hostnames
from app.core.auth import require_auth
from app.core.config import settings
from app.core.database import get_db
from app.models.membership import Membership

router = APIRouter(tags=["engine"])

FEATURES = [
    "source_upload", "apps", "rollback", "exec", "jobs", "registry_credentials",
    "custom_domains", "resolve", "scoped_tokens", "platform_settings", "setup_ui",
]

# Permission sets for scoped tokens (same as the CLI's `token create --preset`).
TOKEN_PRESETS = {
    "viewer": {
        "description": "Read-only: list sites, status and logs",
        "permissions": ["workspace:view", "site:view", "site:logs"],
    },
    "deployer": {
        "description": "Create, deploy, restart, roll back sites and set env vars",
        "permissions": ["workspace:view", "site:view", "site:logs", "site:create", "site:update",
                        "site:deploy", "site:restart", "site:stop", "site:rollback", "site:env"],
    },
    "runner": {
        "description": "Run one-off programs (jobs) only",
        "permissions": ["workspace:view", "workspace:run_jobs"],
    },
    "agent": {
        "description": "For AI tools: deployer + exec into containers + run programs",
        "permissions": ["workspace:view", "workspace:run_jobs", "site:view", "site:logs",
                        "site:create", "site:update", "site:deploy", "site:restart", "site:stop",
                        "site:rollback", "site:env", "site:exec"],
    },
}


@router.get("/api/v1/engine/info")
async def engine_info():
    domain = hostnames.platform_domain()
    return {
        "name": settings.app_name,
        "version": settings.version,
        "platform_domain": domain,
        "site_hostname_pattern": f"{{site}}.{{workspace}}.{{tenant}}.{domain}",
        "sites_https": hostnames.https_enabled(),
        "public_ip": hostnames.public_ip() or None,
        "features": FEATURES,
        "token_presets": TOKEN_PRESETS,
        "custom_domain_dns": (
            f"A record -> {hostnames.public_ip()}" if hostnames.public_ip()
            else "A record -> the engine server's public IP"
        ),
    }


@router.get("/api/v1/me")
async def whoami(db: Session = Depends(get_db), user: dict = Depends(require_auth)):
    sub = user.get("sub")
    memberships = (
        db.query(Membership).filter(Membership.user_id == sub).all() if sub else []
    )
    return {
        "sub": sub,
        "email": user.get("email"),
        "name": user.get("name") or user.get("preferred_username"),
        "auth": user.get("token_type") or "oidc",
        "token_id": user.get("token_id"),
        "token_name": user.get("token_name"),
        "scopes": user.get("scopes"),
        "memberships": [
            {"role": m.role, "resource_type": m.resource_type,
             "resource_id": str(m.resource_id) if m.resource_id else None}
            for m in memberships
        ],
    }
