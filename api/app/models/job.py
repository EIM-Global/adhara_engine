"""
Job model — a one-off program run to completion.

Sites are long-running web services. A Job is the other half of "run small
programs": build (or pull) an image, run it once with a command, capture the
exit code and output, and remove the container. Typical uses: a data script,
a migration, a smoke test, or code an AI assistant just wrote.

Lifecycle: pending -> building -> running -> succeeded | failed | timed_out
           (or cancelled at any point before finishing)
"""

import uuid
from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base

JOB_TERMINAL_STATUSES = ("succeeded", "failed", "timed_out", "cancelled")


class Job(Base):
    __tablename__ = "jobs"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("workspaces.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")

    # ── What to run: an uploaded source tree, or an existing image ──
    upload_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("source_uploads.id", ondelete="SET NULL")
    )
    image: Mapped[str | None] = mapped_column(String(512))
    command: Mapped[list | None] = mapped_column(JSONB)  # argv list; None = image default
    env: Mapped[dict | None] = mapped_column(JSONB, default=dict)

    # ── Limits ──
    timeout_seconds: Mapped[int] = mapped_column(Integer, default=300)
    memory_mb: Mapped[int] = mapped_column(Integer, default=512)
    cpus: Mapped[str] = mapped_column(String(8), default="1")  # string to keep exact
    network: Mapped[bool] = mapped_column(Boolean, default=True)  # outbound internet

    # ── Result ──
    image_ref: Mapped[str | None] = mapped_column(String(512))  # image actually run
    exit_code: Mapped[int | None] = mapped_column(Integer)
    logs: Mapped[str | None] = mapped_column(Text)  # combined stdout+stderr, capped
    build_logs: Mapped[str | None] = mapped_column(Text)
    error: Mapped[str | None] = mapped_column(Text)

    created_by: Mapped[str | None] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
