import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.core.config import settings
from app.core.database import SessionLocal
from app.routers import (
    jobs,
    setup_claim,
    registry_credentials,
    engine,
    source,
    tenants,
    workspaces,
    sites,
    deployments,
    domains,
    services,
    members,
    tokens,
    webhooks,
    linked_services,
    notifications,
    health,
    previews,
    platform,
    registry,
    retention,
    storage,
)
from app.services.container_manager import sync_all_sites

logger = logging.getLogger(__name__)


logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    from app.core.config import validate_secrets
    validate_secrets()

    # Startup: sync site statuses with actual container state
    print("[adhara] Syncing site statuses with Docker...", flush=True)
    db = SessionLocal()
    try:
        result = await sync_all_sites(db)
        print(f"[adhara] Status sync complete: {result['synced']}/{result['total']} sites updated", flush=True)
    except Exception as e:
        print(f"[adhara] Status sync failed (non-fatal): {e}", flush=True)
    finally:
        db.close()
    yield


app = FastAPI(
    title="Adhara Engine",
    description="Multi-tenant frontend deployment platform. Copyright 2026 EIM Global Solutions, LLC.",
    version="0.1.0",
    lifespan=lifespan,
    docs_url="/docs" if settings.debug else None,
    redoc_url="/redoc" if settings.debug else None,
    openapi_url="/openapi.json" if settings.debug else None,
)

app.include_router(tenants.router)
app.include_router(workspaces.router)
app.include_router(sites.router)
app.include_router(deployments.router)
app.include_router(domains.router)
app.include_router(services.router)
app.include_router(members.router)
app.include_router(tokens.router)
app.include_router(webhooks.router)
app.include_router(linked_services.router)
app.include_router(notifications.router)
app.include_router(health.router)
app.include_router(previews.router)
app.include_router(platform.router)
app.include_router(registry.router)
app.include_router(source.router)
app.include_router(jobs.router)
app.include_router(registry_credentials.router)
app.include_router(engine.router)
app.include_router(retention.router)
app.include_router(storage.router)
app.include_router(setup_claim.router)


# ── Rate Limiting ─────────────────────────────────────────────────
try:
    from slowapi import Limiter, _rate_limit_exceeded_handler
    from slowapi.util import get_remote_address
    from slowapi.errors import RateLimitExceeded
    from slowapi.middleware import SlowAPIMiddleware

    limiter = Limiter(
        key_func=get_remote_address,
        default_limits=["10/second"],
    )
    app.state.limiter = limiter
    app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)
    app.add_middleware(SlowAPIMiddleware)
except ImportError:
    pass  # slowapi not installed — rate limiting disabled


@app.get("/health")
async def health():
    result = {"status": "healthy", "service": "adhara-engine-api"}
    if settings.debug:
        result["version"] = settings.version
    return result


@app.get("/")
async def root():
    result = {"name": "Adhara Engine"}
    if settings.debug:
        result["version"] = settings.version
        result["docs"] = "/docs"
    return result
