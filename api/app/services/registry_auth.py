"""Pull images from container registries with stored credentials.

Every place the engine pulls an image (pipeline build/deploy, restart,
rollback, jobs) goes through `ensure_image()`, which:
  * finds the registry login for the image (workspace first, then tenant-wide),
  * pulls with it, surfacing auth failures with an actionable message,
  * returns the image pinned to its digest (repo@sha256:...) when known, so a
    deployment records exactly what ran and rollbacks are exact even for
    mutable tags like :latest.
"""

from __future__ import annotations

import re
import uuid
from typing import Callable

from docker.errors import APIError, ImageNotFound
from docker.utils import parse_repository_tag
from sqlalchemy.orm import Session

from app.core.encryption import decrypt_value
from app.models.registry_credential import RegistryCredential

DOCKER_HUB = "docker.io"
_HUB_ALIASES = {
    "docker.io", "index.docker.io", "registry-1.docker.io", "registry.hub.docker.com", "hub.docker.com",
}
# Loose check: no whitespace/control chars, doesn't start with '-' (no flag injection).
_IMAGE_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._\-/:@+]*$")
_AUTH_ERRORS = ("unauthorized", "authentication required", "denied", "no basic auth credentials",
                "forbidden", "access to the resource is denied")

Log = Callable[[str], None] | None


class RegistryError(RuntimeError):
    """A pull or login failed; the message is safe to show (never contains a password)."""


def normalize_registry(value: str) -> str:
    """'https://GHCR.io/v2/' -> 'ghcr.io'; Docker Hub aliases -> 'docker.io'."""
    host = value.strip().lower()
    host = re.sub(r"^[a-z]+://", "", host).split("/", 1)[0]
    if not re.fullmatch(r"[a-z0-9]([a-z0-9.\-]*[a-z0-9])?(:\d+)?", host):
        raise ValueError(f"'{value}' is not a registry host (e.g. ghcr.io, docker.io, registry.example.com:5000)")
    return DOCKER_HUB if host in _HUB_ALIASES else host


def validate_image_ref(ref: str) -> str:
    ref = (ref or "").strip()
    if not ref or len(ref) > 512 or not _IMAGE_RE.match(ref):
        raise ValueError(f"'{ref}' is not a valid image reference (e.g. ghcr.io/org/app:1.2)")
    return ref


def registry_of(image_ref: str) -> str:
    """Registry host an image reference is pulled from (Docker's own rules)."""
    first, sep, _ = image_ref.partition("/")
    if not sep or ("." not in first and ":" not in first and first != "localhost"):
        return DOCKER_HUB
    return normalize_registry(first)


def _server_address(registry: str) -> str:
    return "https://index.docker.io/v1/" if registry == DOCKER_HUB else registry


def find_credential(
    db: Session, registry: str, *, tenant_id: uuid.UUID | str | None, workspace_id: uuid.UUID | str | None
) -> RegistryCredential | None:
    if not tenant_id:
        return None
    q = db.query(RegistryCredential).filter(
        RegistryCredential.tenant_id == tenant_id, RegistryCredential.registry == registry
    )
    if workspace_id:
        cred = q.filter(RegistryCredential.workspace_id == workspace_id).first()
        if cred:
            return cred
    return q.filter(RegistryCredential.workspace_id.is_(None)).first()


def auth_for_image(
    db: Session, image_ref: str, *, tenant_id, workspace_id
) -> dict | None:
    """docker-py auth_config for the image, or None (anonymous pull)."""
    registry = registry_of(image_ref)
    cred = find_credential(db, registry, tenant_id=tenant_id, workspace_id=workspace_id)
    if not cred:
        return None
    return {
        "username": cred.username,
        "password": decrypt_value(cred.password_encrypted),
        "serveraddress": _server_address(registry),
    }


def _repo_name(image_ref: str) -> str:
    repo, _ = parse_repository_tag(image_ref)
    return repo


def pinned_ref(client, image_ref: str) -> str:
    """repo@sha256:... for an image that came from a registry; image_ref otherwise."""
    if "@sha256:" in image_ref:
        return image_ref
    try:
        digests = client.images.get(image_ref).attrs.get("RepoDigests") or []
    except ImageNotFound:
        return image_ref
    repo = _repo_name(image_ref)
    candidates = {repo, f"docker.io/{repo}", f"docker.io/library/{repo}", f"library/{repo}"}
    for d in digests:
        if d.split("@", 1)[0] in candidates:
            return d
    return image_ref


def _explain(image_ref: str, error: str, had_auth: bool) -> str:
    error = error.strip()
    lowered = error.lower()
    if any(k in lowered for k in _AUTH_ERRORS):
        registry = registry_of(image_ref)
        if had_auth:
            return (f"Pull of {image_ref} was refused with the stored {registry} credentials "
                    f"({error}). Check the username/token and that it can read this image.")
        return (f"Pull of {image_ref} failed: {error}. If the image is private, add a login: "
                f"`adhara-engine registry login {registry} -w TENANT/WORKSPACE` "
                f"(or PUT /api/v1/workspaces/{{id}}/registry-credentials).")
    return f"Pull of {image_ref} failed: {error}"


def pull_image(client, image_ref: str, auth_config: dict | None, log: Log = None) -> str:
    """Pull and return the pinned reference. Raises RegistryError."""
    repo, tag = parse_repository_tag(image_ref)
    if log:
        who = f" as {auth_config['username']}" if auth_config else ""
        log(f"Pulling {image_ref}{who}...")
    last_status = None
    try:
        for chunk in client.api.pull(repo, tag=tag or "latest", stream=True, decode=True,
                                     auth_config=auth_config):
            if "error" in chunk:
                raise RegistryError(_explain(image_ref, chunk["error"], bool(auth_config)))
            status = chunk.get("status")
            # Per-layer progress is noise; keep the summary lines.
            if log and status and not chunk.get("progressDetail") and status != last_status \
                    and not status.startswith(("Pulling fs layer", "Waiting", "Verifying", "Download complete",
                                               "Extracting", "Pull complete", "Already exists")):
                log(status)
                last_status = status
    except APIError as e:
        raise RegistryError(_explain(image_ref, str(e.explanation or e), bool(auth_config))) from e
    pinned = pinned_ref(client, image_ref)
    if log:
        log(f"Pulled {pinned}")
    return pinned


def ensure_image(
    client,
    image_ref: str,
    auth_config: dict | None,
    *,
    always_pull: bool = False,
    log: Log = None,
) -> str:
    """Make sure the image is in the local daemon; pull it when missing (or always).

    Returns the reference to run: digest-pinned after a pull, unchanged when the
    image was already present and no pull was requested.
    """
    if not always_pull:
        try:
            client.images.get(image_ref)
            if log:
                log(f"Using local image {image_ref}")
            return image_ref
        except ImageNotFound:
            pass
    return pull_image(client, image_ref, auth_config, log)


def verify_login(client, registry: str, username: str, password: str) -> None:
    """Check credentials against the registry (docker login). Raises RegistryError."""
    try:
        client.login(username=username, password=password, registry=_server_address(registry),
                     reauth=True)
    except APIError as e:
        raise RegistryError(f"Login to {registry} failed: {e.explanation or e}") from e
    except Exception as e:  # connection errors etc.
        raise RegistryError(f"Login to {registry} failed: {e}") from e
