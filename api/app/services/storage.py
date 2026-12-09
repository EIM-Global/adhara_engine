"""
Storage connections and site mounts — validation, deploy wiring and checks.

How each kind reaches a container:

  volume     Docker volume "ae-storage-<id>", mounted at the mount path. A sub
             path selects a folder inside it (created on first use).
  host_path  bind mount of <path>/<sub path> from the engine host. Only under the
             roots in STORAGE_HOST_ROOTS (empty = host paths disabled).
  s3 / gcs   mode "mount": a FUSE mount through the rclone Docker volume plugin
             (one volume per site mount, "ae-mnt-..."); needs the plugin on the
             engine host (scripts/install-storage-plugin.sh).
             mode "env": no mount — bucket, prefix and credentials are passed in
             env vars for the app's S3 / GCS SDK. Works everywhere.

Every mount also sets <PREFIX>_PATH (mode "mount") or <PREFIX>_BUCKET etc.
(mode "env") so apps don't hard-code locations.
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import posixpath
import re
import tarfile
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from urllib.parse import urlparse

import httpx
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.encryption import decrypt_value, encrypt_value
from app.models.site import Site
from app.models.storage import SiteMount, StorageConnection

logger = logging.getLogger(__name__)

KINDS = ("volume", "host_path", "s3", "gcs")
BUCKET_KINDS = ("s3", "gcs")
MODES = ("mount", "env")
S3_PROVIDERS = ("AWS", "Minio", "Cloudflare", "Wasabi", "DigitalOcean", "Backblaze", "GCS", "Ceph", "Other")
CACHE_MODES = ("off", "minimal", "writes", "full")
CREDENTIALS_DIR = "/run/adhara/storage"
LABEL = "adhara.storage"

NAME_RE = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")
ENV_PREFIX_RE = re.compile(r"^[A-Z][A-Z0-9_]{0,62}$")
S3_BUCKET_RE = re.compile(r"^[a-z0-9][a-z0-9.\-]{1,61}[a-z0-9]$")
GCS_BUCKET_RE = re.compile(r"^[a-z0-9][a-z0-9._\-]{1,220}[a-z0-9]$")
# Container paths a mount may not cover: the OS, and runtime/kernel filesystems.
FORBIDDEN_TARGETS = ("/proc", "/sys", "/dev", "/etc", "/bin", "/sbin", "/lib", "/lib32", "/lib64",
                     "/usr", "/boot", "/run", "/var/run")


class StorageError(ValueError):
    """Invalid storage settings, or storage that can't be used right now."""


# ── Validation ───────────────────────────────────────────────


def _clean_rel(path: str | None, what: str) -> str:
    """Normalise a relative path inside storage; '' for the root."""
    p = (path or "").strip().strip("/")
    if not p:
        return ""
    if "\\" in p or any(c in p for c in ":,\n\r\x00"):
        raise StorageError(f"{what} contains characters that aren't allowed")
    norm = posixpath.normpath(p)
    if norm in (".", "") or norm.startswith("..") or "/../" in f"/{norm}/":
        raise StorageError(f"{what} must stay inside the storage (no '..')")
    return norm


def _host_roots() -> list[str]:
    return [posixpath.normpath(r.strip()) for r in settings.storage_host_roots.split(",") if r.strip()]


def validate_host_path(path: str) -> str:
    if not path or not path.startswith("/"):
        raise StorageError("path must be an absolute directory on the engine host")
    if any(c in path for c in ":,\n\r\x00"):
        raise StorageError("path contains characters that aren't allowed")
    norm = posixpath.normpath(path)
    roots = _host_roots()
    if not roots:
        raise StorageError("Host paths are disabled on this engine. A platform admin can allow folders "
                           "with STORAGE_HOST_ROOTS (e.g. /srv/adhara) in the engine's .env.")
    if not any(norm == r or norm.startswith(r.rstrip("/") + "/") for r in roots):
        raise StorageError(f"{norm} is outside the allowed host folders: {', '.join(roots)}")
    return norm


def validate_connection(kind: str, name: str, config: dict | None, secret: dict | None,
                        *, existing_secret: dict | None = None) -> tuple[dict, dict | None]:
    """Check and normalise a connection. Returns (config, secret or None)."""
    if kind not in KINDS:
        raise StorageError(f"kind must be one of: {', '.join(KINDS)}")
    if not NAME_RE.match(name or ""):
        raise StorageError("name must be lowercase letters, digits and dashes (max 63), e.g. 'uploads'")
    config = dict(config or {})
    secret = {k: v for k, v in (secret or {}).items() if v not in (None, "")}
    cfg: dict = {}

    if kind == "volume":
        if secret:
            raise StorageError("volumes take no credentials")
    elif kind == "host_path":
        cfg["path"] = validate_host_path(str(config.get("path") or ""))
        if secret:
            raise StorageError("host paths take no credentials")
    elif kind == "s3":
        bucket = str(config.get("bucket") or "").strip()
        if not S3_BUCKET_RE.match(bucket):
            raise StorageError("bucket must be a valid S3 bucket name (3-63 lowercase letters, digits, '.', '-')")
        cfg["bucket"] = bucket
        cfg["prefix"] = _clean_rel(config.get("prefix"), "prefix")
        endpoint = str(config.get("endpoint") or "").strip().rstrip("/")
        if endpoint:
            u = urlparse(endpoint if "://" in endpoint else f"https://{endpoint}")
            if u.scheme not in ("http", "https") or not u.hostname or u.path not in ("", "/"):
                raise StorageError("endpoint must be a URL like https://s3.example.com or http://minio:9000")
            endpoint = f"{u.scheme}://{u.netloc}"
        cfg["endpoint"] = endpoint
        cfg["region"] = str(config.get("region") or ("us-east-1" if not endpoint else "")).strip()
        provider = str(config.get("provider") or ("AWS" if not endpoint else "Other"))
        if provider not in S3_PROVIDERS:
            raise StorageError(f"provider must be one of: {', '.join(S3_PROVIDERS)}")
        cfg["provider"] = provider
        keys = {k: secret.get(k) for k in ("access_key_id", "secret_access_key")}
        if any(keys.values()) and not all(keys.values()):
            raise StorageError("give both access_key_id and secret_access_key, or neither "
                               "(neither = use the engine host's IAM role)")
        unknown = set(secret) - set(keys)
        if unknown:
            raise StorageError(f"unknown credential field(s): {', '.join(sorted(unknown))}")
        secret = {k: v for k, v in keys.items() if v} or None
    elif kind == "gcs":
        bucket = str(config.get("bucket") or "").strip()
        if not GCS_BUCKET_RE.match(bucket):
            raise StorageError("bucket must be a valid Cloud Storage bucket name")
        cfg["bucket"] = bucket
        cfg["prefix"] = _clean_rel(config.get("prefix"), "prefix")
        if config.get("project_number"):
            cfg["project_number"] = str(config["project_number"]).strip()
        raw = secret.get("service_account_json")
        unknown = set(secret) - {"service_account_json"}
        if unknown:
            raise StorageError(f"unknown credential field(s): {', '.join(sorted(unknown))}")
        if raw:
            try:
                sa = json.loads(raw) if isinstance(raw, str) else dict(raw)
            except (ValueError, TypeError):
                raise StorageError("service_account_json must be the JSON key file of a service account")
            if sa.get("type") != "service_account" or not sa.get("client_email") or not sa.get("private_key"):
                raise StorageError("service_account_json must be a service-account key "
                                   "(type, client_email and private_key)")
            secret = {"service_account_json": json.dumps(sa)}
        else:
            secret = None

    if kind in BUCKET_KINDS:
        mode = str(config.get("cache_mode") or "writes")
        if mode not in CACHE_MODES:
            raise StorageError(f"cache_mode must be one of: {', '.join(CACHE_MODES)}")
        cfg["cache_mode"] = mode
    if kind not in BUCKET_KINDS:
        secret = None
    if secret is None and existing_secret and kind in BUCKET_KINDS:
        secret = existing_secret  # an update that doesn't touch the credentials keeps them
    return cfg, secret


def validate_mount(conn: StorageConnection, *, mode: str, mount_path: str | None, sub_path: str | None,
                   env_prefix: str | None) -> dict:
    if mode not in MODES:
        raise StorageError("mode must be 'mount' (files at a path) or 'env' (credentials in env vars)")
    if mode == "env" and conn.kind not in BUCKET_KINDS:
        raise StorageError("mode 'env' is for S3 and GCS buckets; volumes and host paths are mounted")
    prefix = (env_prefix or f"STORAGE_{conn.name.upper().replace('-', '_')}").strip()
    if not ENV_PREFIX_RE.match(prefix):
        raise StorageError("env_prefix must be uppercase letters, digits and underscores, e.g. STORAGE_UPLOADS")
    sub = _clean_rel(sub_path, "sub_path")
    if mode == "env":
        target = f"env:{prefix}"  # unique per site, no filesystem path
    else:
        target = (mount_path or "").strip()
        if not target.startswith("/") or any(c in target for c in ":,\n\r\x00"):
            raise StorageError("mount_path must be an absolute path in the container, e.g. /app/data")
        target = posixpath.normpath(target)
        if target == "/":
            raise StorageError("mount_path can't be the container's root")
        for bad in FORBIDDEN_TARGETS:
            if target == bad or target.startswith(bad + "/"):
                raise StorageError(f"mount_path can't be under {bad} (system directory)")
    return {"mode": mode, "mount_path": target, "sub_path": sub, "env_prefix": prefix}


# ── Secrets and public views ─────────────────────────────────


def seal(secret: dict | None) -> str | None:
    return encrypt_value(json.dumps(secret)) if secret else None


def unseal(conn: StorageConnection) -> dict:
    if not conn.secret_encrypted:
        return {}
    try:
        return json.loads(decrypt_value(conn.secret_encrypted))
    except Exception:
        logger.error("Could not decrypt credentials of storage %s", conn.id)
        return {}


def credential_hint(conn: StorageConnection) -> str | None:
    s = unseal(conn)
    if conn.kind == "s3" and s.get("access_key_id"):
        k = s["access_key_id"]
        return f"access key {k[:4]}…{k[-4:]}" if len(k) > 8 else "access key set"
    if conn.kind == "gcs" and s.get("service_account_json"):
        try:
            return json.loads(s["service_account_json"]).get("client_email")
        except ValueError:
            return "service account key set"
    if conn.kind in BUCKET_KINDS:
        return "engine host credentials (IAM role / workload identity)"
    return None


def volume_name(conn: StorageConnection) -> str:
    return f"ae-storage-{conn.id}"


def describe_location(conn: StorageConnection) -> str:
    c = conn.config or {}
    if conn.kind == "volume":
        return f"Docker volume {volume_name(conn)}"
    if conn.kind == "host_path":
        return c.get("path", "")
    path = "/".join(x for x in (c.get("bucket"), c.get("prefix")) if x)
    if conn.kind == "s3":
        return f"s3://{path}" + (f" at {c['endpoint']}" if c.get("endpoint") else "")
    return f"gs://{path}"


# ── Docker helpers ───────────────────────────────────────────


def _docker():
    import docker
    return docker.from_env()


def plugin_status(client=None) -> dict:
    """Whether bucket mounts (rclone volume plugin) are available on this engine."""
    name = settings.storage_rclone_plugin
    try:
        client = client or _docker()
        for p in client.plugins.list():
            ref = p.attrs.get("PluginReference") or ""
            if p.name.split(":")[0] == name or "docker-volume-rclone" in ref or "docker-volume-rclone" in p.name:
                return {"installed": True, "enabled": bool(p.enabled), "name": p.name,
                        "driver": p.name.split(":")[0]}
    except Exception as e:
        return {"installed": False, "enabled": False, "error": str(e)}
    return {"installed": False, "enabled": False}


def _join(*parts: str | None) -> str:
    return "/".join(p.strip("/") for p in parts if p and p.strip("/"))


def rclone_options(conn: StorageConnection, mount: SiteMount) -> dict:
    """Driver options for the rclone volume plugin (see rclone.org/docker)."""
    c, s = conn.config or {}, unseal(conn)
    opts = {
        "type": conn.kind if conn.kind == "s3" else "gcs",
        "path": _join(c.get("bucket"), c.get("prefix"), mount.sub_path),
        "allow-other": "true",
        "vfs-cache-mode": c.get("cache_mode") or "writes",
    }
    if mount.read_only:
        opts["read-only"] = "true"
    if conn.kind == "s3":
        opts["s3-provider"] = c.get("provider") or "AWS"
        if c.get("region"):
            opts["s3-region"] = c["region"]
        if c.get("endpoint"):
            opts["s3-endpoint"] = c["endpoint"]
        if s.get("access_key_id"):
            opts["s3-access-key-id"] = s["access_key_id"]
            opts["s3-secret-access-key"] = s["secret_access_key"]
        else:
            opts["s3-env-auth"] = "true"
    else:
        opts["gcs-bucket-policy-only"] = "true"
        if c.get("project_number"):
            opts["gcs-project-number"] = c["project_number"]
        if s.get("service_account_json"):
            opts["gcs-service-account-credentials"] = s["service_account_json"]
        else:
            opts["gcs-env-auth"] = "true"
    return opts


def mount_volume_name(mount: SiteMount, opts: dict) -> str:
    """Volume names change with their options: Docker can't update a volume in place."""
    digest = hashlib.sha256(json.dumps(opts, sort_keys=True).encode()).hexdigest()[:10]
    return f"ae-mnt-{str(mount.id)[:13]}-{digest}"


def _tar_dirs(dirs: list[str]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        seen: set[str] = set()
        for d in dirs:
            parts = d.split("/")
            for i in range(1, len(parts) + 1):
                p = "/".join(parts[:i])
                if p in seen:
                    continue
                seen.add(p)
                info = tarfile.TarInfo(p)
                info.type = tarfile.DIRTYPE
                info.mode = 0o777
                tar.addfile(info)
    return buf.getvalue()


def tar_files(files: dict[str, bytes]) -> bytes:
    """Tar of absolute-path files (read-only), for container.put_archive('/').

    Holds no folder entries, so folders the image already has (such as /run)
    keep their own mode; Docker creates missing parent folders itself."""
    buf = io.BytesIO()
    now = time.time()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for path, data in files.items():
            info = tarfile.TarInfo(path.lstrip("/"))
            info.size = len(data)
            info.mode = 0o444
            info.mtime = now
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def ensure_subdirs(client, image: str, source: str, source_type: str, subdirs: list[str]) -> None:
    """Create folders inside a volume / host directory before mounting a sub path of it.

    Uses a never-started container of the site's own image: Docker writes the
    archive straight into the mounted storage."""
    import docker

    mount = docker.types.Mount("/mnt/adhara-init", source, type=source_type)
    holder = client.containers.create(image, mounts=[mount], entrypoint=["true"], command=[],
                                      labels={LABEL: "init"})
    try:
        holder.put_archive("/mnt/adhara-init", _tar_dirs(subdirs))
    finally:
        holder.remove(force=True)


# ── Deploy plan ──────────────────────────────────────────────


@dataclass
class StoragePlan:
    mounts: list = field(default_factory=list)       # docker.types.Mount
    env: dict = field(default_factory=dict)
    files: dict = field(default_factory=dict)        # container path -> bytes
    notes: list = field(default_factory=list)
    # (kind, source, subpaths) to create before start
    subdirs: list = field(default_factory=list)
    # (name, driver, options, labels) volumes to create if missing
    volumes: list = field(default_factory=list)
    volume_names: set = field(default_factory=set)

    @property
    def empty(self) -> bool:
        return not (self.mounts or self.env or self.files)


def site_mounts(db: Session, site_id) -> list[SiteMount]:
    return (db.query(SiteMount).filter(SiteMount.site_id == site_id)
            .order_by(SiteMount.created_at).all())


def plan_for_site(db: Session, site: Site, *, plugin: dict | None = None) -> StoragePlan:
    """What a deploy of `site` must add to its container. Raises StorageError."""
    import docker

    plan = StoragePlan()
    mounts = site_mounts(db, site.id)
    if not mounts:
        return plan
    for m in mounts:
        conn = m.storage
        prefix = m.env_prefix or f"STORAGE_{conn.name.upper().replace('-', '_')}"
        c = conn.config or {}
        if m.mode == "env":
            s = unseal(conn)
            plan.env[f"{prefix}_BUCKET"] = c.get("bucket", "")
            plan.env[f"{prefix}_PREFIX"] = _join(c.get("prefix"), m.sub_path)
            if conn.kind == "s3":
                plan.env[f"{prefix}_PROVIDER"] = c.get("provider", "")
                if c.get("region"):
                    plan.env[f"{prefix}_REGION"] = c["region"]
                if c.get("endpoint"):
                    plan.env[f"{prefix}_ENDPOINT"] = c["endpoint"]
                if s.get("access_key_id"):
                    plan.env[f"{prefix}_ACCESS_KEY_ID"] = s["access_key_id"]
                    plan.env[f"{prefix}_SECRET_ACCESS_KEY"] = s["secret_access_key"]
                if m.standard_env:
                    if s.get("access_key_id"):
                        plan.env["AWS_ACCESS_KEY_ID"] = s["access_key_id"]
                        plan.env["AWS_SECRET_ACCESS_KEY"] = s["secret_access_key"]
                    if c.get("region"):
                        plan.env["AWS_REGION"] = plan.env["AWS_DEFAULT_REGION"] = c["region"]
                    if c.get("endpoint"):
                        plan.env["AWS_ENDPOINT_URL_S3"] = c["endpoint"]
            else:
                if s.get("service_account_json"):
                    path = f"{CREDENTIALS_DIR}/{conn.name}-{str(conn.id)[:8]}.json"
                    plan.files[path] = s["service_account_json"].encode()
                    plan.env[f"{prefix}_CREDENTIALS_FILE"] = path
                    if m.standard_env:
                        plan.env["GOOGLE_APPLICATION_CREDENTIALS"] = path
                if c.get("project_number"):
                    plan.env[f"{prefix}_PROJECT_NUMBER"] = c["project_number"]
            continue

        plan.env[f"{prefix}_PATH"] = m.mount_path
        if conn.kind == "volume":
            vol = volume_name(conn)
            plan.volumes.append((vol, "local", {}, {LABEL: "volume", "adhara.storage_id": str(conn.id)}))
            mnt = docker.types.Mount(m.mount_path, vol, type="volume", read_only=m.read_only)
            if m.sub_path:
                mnt.setdefault("VolumeOptions", {})["Subpath"] = m.sub_path
                plan.subdirs.append(("volume", vol, m.sub_path))
            plan.mounts.append(mnt)
        elif conn.kind == "host_path":
            root = validate_host_path(c.get("path", ""))  # roots may have changed since
            source = posixpath.join(root, m.sub_path) if m.sub_path else root
            if m.sub_path:
                plan.subdirs.append(("bind", root, m.sub_path))
            plan.mounts.append(docker.types.Mount(m.mount_path, source, type="bind", read_only=m.read_only))
        else:
            plugin = plugin if plugin is not None else plugin_status()
            if not (plugin.get("installed") and plugin.get("enabled")):
                raise StorageError(
                    f"{m.mount_path}: mounting {conn.kind.upper()} buckets needs the rclone volume plugin on the "
                    "engine host (scripts/install-storage-plugin.sh). Or change this mount to mode 'env' so the "
                    "app reads the bucket with its SDK.")
            opts = rclone_options(conn, m)
            vol = mount_volume_name(m, opts)
            plan.volumes.append((vol, plugin.get("driver") or settings.storage_rclone_plugin, opts,
                                 {LABEL: "bucket", "adhara.site_id": str(site.id),
                                  "adhara.mount_id": str(m.id)}))
            plan.volume_names.add(vol)
            plan.mounts.append(docker.types.Mount(m.mount_path, vol, type="volume", read_only=m.read_only))
            plan.notes.append(f"{m.mount_path}: {describe_location(conn)} via rclone")
    return plan


def prepare(client, plan: StoragePlan, image: str, log=None) -> None:
    """Create volumes and sub-folders a plan needs (blocking)."""
    import docker

    log = log or (lambda _m: None)
    for name, driver, opts, labels in plan.volumes:
        try:
            client.volumes.get(name)
        except docker.errors.NotFound:
            client.volumes.create(name=name, driver=driver, driver_opts=opts or None, labels=labels)
            log(f"Created volume {name}" + (f" ({driver})" if driver != "local" else ""))
    by_source: dict[tuple[str, str], list[str]] = {}
    for kind, source, sub in plan.subdirs:
        by_source.setdefault((kind, source), []).append(sub)
    for (kind, source), subs in by_source.items():
        ensure_subdirs(client, image, source, kind, subs)


def cleanup_bucket_volumes(client, site_id: str, keep: set[str]) -> int:
    """Remove a site's rclone volumes that no current mount uses (old settings)."""
    removed = 0
    try:
        vols = client.volumes.list(filters={"label": [f"{LABEL}=bucket", f"adhara.site_id={site_id}"]})
    except Exception:
        return 0
    for v in vols:
        if v.name in keep:
            continue
        try:
            v.remove()
            removed += 1
        except Exception:
            pass  # still used by a stopped container; next time
    return removed


def remove_volume(conn: StorageConnection) -> bool:
    """Delete the Docker volume of a 'volume' connection (its data)."""
    import docker

    try:
        _docker().volumes.get(volume_name(conn)).remove()
        return True
    except docker.errors.NotFound:
        return False


# ── Connection checks ────────────────────────────────────────


def _gcs_token(sa: dict) -> str:
    import jwt

    now = int(time.time())
    assertion = jwt.encode(
        {"iss": sa["client_email"], "scope": "https://www.googleapis.com/auth/devstorage.read_only",
         "aud": sa.get("token_uri") or "https://oauth2.googleapis.com/token", "iat": now, "exp": now + 600},
        sa["private_key"], algorithm="RS256",
    )
    r = httpx.post(sa.get("token_uri") or "https://oauth2.googleapis.com/token", timeout=10,
                   data={"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer", "assertion": assertion})
    if r.status_code != 200:
        raise StorageError(f"Google rejected the service-account key: {r.text[:200]}")
    return r.json()["access_token"]


def check(conn: StorageConnection) -> tuple[bool, str]:
    """Try the connection from the engine. Returns (ok, message)."""
    c, s = conn.config or {}, unseal(conn)
    try:
        if conn.kind == "volume":
            import docker
            try:
                v = _docker().volumes.get(volume_name(conn))
                return True, f"Docker volume {v.name} exists"
            except docker.errors.NotFound:
                return True, f"Docker volume {volume_name(conn)} is created on first use"
        if conn.kind == "host_path":
            validate_host_path(c.get("path", ""))
            return True, f"{c.get('path')} is in an allowed host folder; it must exist on the engine host"
        if conn.kind == "s3":
            from minio import Minio

            if not s.get("access_key_id"):
                return True, "Uses the engine host's IAM role; it can't be verified from here"
            endpoint = c.get("endpoint") or "https://s3.amazonaws.com"
            u = urlparse(endpoint)
            client = Minio(u.netloc, access_key=s["access_key_id"], secret_key=s["secret_access_key"],
                           secure=u.scheme == "https", region=c.get("region") or None)
            if not client.bucket_exists(c["bucket"]):
                return False, f"Bucket {c['bucket']} not found (or not visible to these credentials)"
            n = sum(1 for _ in zip(range(1), client.list_objects(c["bucket"], prefix=c.get("prefix") or None)))
            return True, f"Connected to {c['bucket']}" + (" (prefix has objects)" if n else " (no objects yet)")
        if conn.kind == "gcs":
            if not s.get("service_account_json"):
                return True, "Uses the engine host's Google credentials; it can't be verified from here"
            token = _gcs_token(json.loads(s["service_account_json"]))
            r = httpx.get(f"https://storage.googleapis.com/storage/v1/b/{c['bucket']}/o", timeout=10,
                          params={"maxResults": 1, "prefix": c.get("prefix") or ""},
                          headers={"Authorization": f"Bearer {token}"})
            if r.status_code == 200:
                return True, f"Connected to gs://{c['bucket']}"
            msg = (r.json().get("error") or {}).get("message", r.text[:200]) if r.content else r.reason_phrase
            return False, f"Cloud Storage said {r.status_code}: {msg}"
    except StorageError as e:
        return False, str(e)
    except Exception as e:
        return False, f"{type(e).__name__}: {e}"
    return False, "Unknown storage kind"


def record_check(db: Session, conn: StorageConnection) -> tuple[bool, str]:
    ok, message = check(conn)
    # A check is not a settings change: keep updated_at, which tells sites
    # whether their running container has the connection's current settings.
    db.query(StorageConnection).filter(StorageConnection.id == conn.id).update({
        StorageConnection.last_check_at: datetime.now(timezone.utc),
        StorageConnection.last_check_ok: ok,
        StorageConnection.last_check_message: message[:1000],
        StorageConnection.updated_at: StorageConnection.updated_at,
    }, synchronize_session=False)
    db.commit()
    db.refresh(conn)
    return ok, message

