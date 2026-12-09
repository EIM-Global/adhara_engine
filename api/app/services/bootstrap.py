"""First admin access: create a platform-admin API token, and the one-time
setup-code claim used by marketplace images.

A marketplace image ships without any credentials. On first boot the image
writes the SHA-256 of a setup code into SETUP_CODE_SHA256 (on AWS the code is
the EC2 instance ID, on Google Cloud a random code from the deployment). The
first person to present that code gets a platform-admin token; after that the
claim is closed for good.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
import time
import uuid
from datetime import datetime, timezone

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.api_token import APIToken
from app.models.membership import Membership
from app.models.platform_setting import PlatformSetting

CLAIMED_KEY = "setup_claimed_at"
MAX_FAILURES = 10          # per window, across all clients
WINDOW_SECONDS = 15 * 60

_lock = threading.Lock()
_failures: list[float] = []


class ClaimError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def create_admin_token(db: Session, name: str = "Bootstrap Admin Token",
                       user_id: str = "bootstrap-admin", email: str | None = None) -> str:
    """Create a platform-admin token (and the membership RBAC checks). Commits.
    Returns the raw token, which is shown only once."""
    raw = f"ae_live_{secrets.token_urlsafe(32)}"
    db.add(APIToken(
        id=uuid.uuid4(), user_id=user_id, name=name,
        token_hash=hashlib.sha256(raw.encode()).hexdigest(), token_prefix=raw[:16],
        scopes=[{"resource_type": "platform", "resource_id": "*", "permissions": ["*"]}],
    ))
    exists = (db.query(Membership)
              .filter(Membership.user_id == user_id, Membership.resource_type == "platform",
                      Membership.role == "platform_admin").first())
    if not exists:
        db.add(Membership(
            id=uuid.uuid4(), user_id=user_id, user_email=email or f"{user_id}@adhara.local",
            resource_type="platform", resource_id=None, role="platform_admin", granted_by="bootstrap",
        ))
    db.commit()
    return raw


def claim_status(db: Session) -> dict:
    enabled = bool(settings.setup_code_sha256)
    claimed = db.get(PlatformSetting, CLAIMED_KEY) is not None
    return {
        "available": enabled and not claimed,
        "claimed": claimed,
        "hint": settings.setup_code_hint or None if enabled else None,
    }


def _limited() -> bool:
    now = time.monotonic()
    with _lock:
        _failures[:] = [t for t in _failures if now - t < WINDOW_SECONDS]
        return len(_failures) >= MAX_FAILURES


def _record_failure() -> None:
    with _lock:
        _failures.append(time.monotonic())


def claim(db: Session, code: str, *, email: str | None = None) -> str:
    """Exchange the setup code for the first admin token. Raises ClaimError."""
    expected = settings.setup_code_sha256.strip().lower()
    if not expected:
        raise ClaimError(404, "This engine has no setup code; create a token with `make token` on the server")
    if db.get(PlatformSetting, CLAIMED_KEY) is not None:
        raise ClaimError(409, "This engine has already been set up. Sign in with an API token.")
    if _limited():
        raise ClaimError(429, "Too many wrong setup codes. Wait 15 minutes and try again.")
    given = hashlib.sha256((code or "").strip().encode()).hexdigest()
    if not hmac.compare_digest(given, expected):
        _record_failure()
        raise ClaimError(403, "That setup code is not right")
    # Claim first (primary key): two people racing can't both get a token.
    db.add(PlatformSetting(key=CLAIMED_KEY, value=datetime.now(timezone.utc).isoformat(),
                           updated_by=email or "setup-claim"))
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise ClaimError(409, "This engine has already been set up. Sign in with an API token.")
    return create_admin_token(db, name="Owner (setup code)", user_id="bootstrap-admin", email=email)
