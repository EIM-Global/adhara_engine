from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    # Core
    app_name: str = "Adhara Engine"
    version: str = "0.1.0"
    debug: bool = False

    # Database
    database_url: str = ""

    # Redis
    redis_url: str = "redis://redis:6379"

    # MinIO
    minio_endpoint: str = "minio:9000"
    minio_access_key: str = ""
    minio_secret_key: str = ""
    minio_secure: bool = False

    # OIDC provider (Logto, Zitadel, or any OIDC-compliant provider)
    oidc_internal_url: str = "http://logto:3001"
    oidc_issuer: str = "http://localhost:3001"
    oidc_jwks_path: str = "/oidc/jwks"
    oidc_userinfo_path: str = "/oidc/me"
    oidc_client_id: str = ""

    # Legacy Zitadel aliases (used when --profile zitadel is active)
    zitadel_domain: str = ""
    zitadel_issuer: str = ""

    # Port pool for deployed sites
    # Starts at 4001 to avoid conflicts with engine services
    # (Logto=3001, Grafana=3003, Loki=3100, etc.)
    port_range_start: int = 4001
    port_range_end: int = 5000

    # Engine
    engine_secret_key: str = ""

    # First-boot setup code (marketplace images): SHA-256 of the code, and a
    # hint shown on the sign-in page ("your EC2 instance ID").
    setup_code_sha256: str = ""
    setup_code_hint: str = ""

    # Base domain for auto-generated site hostnames:
    #   {site}.{workspace}.{tenant}.{platform_domain}
    # "localhost" works on the engine host itself (browsers resolve *.localhost).
    # On a server, use a domain with a wildcard DNS record (*.apps.example.com -> IP),
    # or "<public-ip>.sslip.io" for zero-config wildcard DNS.
    platform_domain: str = "localhost"

    # Serve site hostnames over HTTPS too (Let's Encrypt HTTP-01 via Traefik;
    # needs ACME_EMAIL and a real, publicly resolvable platform_domain).
    sites_https: bool = False
    # Deploys wait this long for the new container to answer on its health
    # check path before switching over; if it doesn't, the previous container
    # is put back automatically. 0 = only check the container stays running.
    deploy_health_timeout: int = 60
    # Engine registry API, used by release cleanup to delete old images.
    # Credentials only if the registry has htpasswd auth on.
    registry_api_url: str = "http://registry:5000"
    registry_username: str = ""
    registry_password: str = ""
    # Storage: host folders sites may bind-mount (comma-separated; empty = host
    # paths disabled), and the rclone Docker volume plugin's alias for bucket mounts.
    storage_host_roots: str = ""
    storage_rclone_plugin: str = "rclone"

    # Public IP of the engine server (shown in A record DNS instructions)
    # Set this to the actual public IP once deployed
    engine_public_ip: str = ""

    # Docker Registry host for push/pull commands shown in UI
    # When HTTPS is enabled (ADHARA_DOMAIN set), set to registry.DOMAIN
    # When running locally, the UI derives it from the browser hostname
    registry_host: str = ""

    model_config = {"env_prefix": "", "case_sensitive": False}


settings = Settings()


_KNOWN_WEAK_SECRETS = {
    "dev-secret-change-me",
    "change-me-to-a-random-string",
    "engine",
    "engine-secret",
    "admin",
    "MasterkeyNeedsToHave32Characters",
    "zitadel",
}


def validate_secrets():
    """Validate that required secrets are set and not using known weak values.

    Called during application startup. Raises SystemExit if critical secrets
    are missing or insecure.
    """
    import os

    errors = []
    warnings = []

    # Required — startup fails if missing or weak
    required_checks = [
        ("ENGINE_SECRET_KEY", settings.engine_secret_key),
        ("DATABASE_URL", settings.database_url),
    ]

    for name, value in required_checks:
        if not value:
            errors.append(f"  {name} is not set")
        elif value in _KNOWN_WEAK_SECRETS:
            errors.append(f"  {name} is using a known weak default value")

    # Advisory — warn but don't block startup (may not be configured yet)
    advisory_checks = [
        ("POSTGRES_PASSWORD", os.environ.get("POSTGRES_PASSWORD", "")),
        ("MINIO_SECRET_KEY", settings.minio_secret_key),
        ("GRAFANA_PASSWORD", os.environ.get("GRAFANA_PASSWORD", "")),
        ("ZITADEL_MASTERKEY", os.environ.get("ZITADEL_MASTERKEY", "")),
        ("ZITADEL_DB_PASSWORD", os.environ.get("ZITADEL_DB_PASSWORD", "")),
    ]

    for name, value in advisory_checks:
        if value and value in _KNOWN_WEAK_SECRETS:
            warnings.append(f"  {name} is using a known weak default value")

    if errors:
        msg = "SECURITY: Cannot start with insecure configuration:\n" + "\n".join(errors)
        if warnings:
            msg += "\n\nAdditional warnings:\n" + "\n".join(warnings)
        msg += "\n\nSet proper secrets in .env or environment variables."
        raise SystemExit(msg)

    if warnings:
        import logging
        logger = logging.getLogger("security")
        logger.warning(
            "SECURITY WARNING: Weak default credentials detected:\n"
            + "\n".join(warnings)
            + "\n\nGenerate strong secrets before deploying to production."
        )
