import uuid
from datetime import datetime

from sqlalchemy import Boolean, DateTime, Enum, ForeignKey, Integer, String, Text, func, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base


class Deployment(Base):
    __tablename__ = "deployments"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    site_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("sites.id", ondelete="CASCADE"), nullable=False, index=True
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    source_ref: Mapped[str | None] = mapped_column(String(255))
    image_tag: Mapped[str | None] = mapped_column(String(512))
    container_port: Mapped[int | None] = mapped_column(Integer)
    host_port: Mapped[int | None] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(
        Enum(
            "queued", "building", "pushing", "deploying", "live",
            "failed", "rolled_back",
            name="deployment_status",
        ),
        default="queued",
    )
    build_logs: Mapped[str | None] = mapped_column(Text)
    deploy_logs: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    deployed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    deployed_by: Mapped[str | None] = mapped_column(String(255))
    # What made this release: build | rollback | restart | deploy (see services/releases.py)
    trigger: Mapped[str | None] = mapped_column(String(32))
    # Config it ran with — container_port, health_check_path, runtime_env — so a
    # rollback can put back exactly this release.
    config_snapshot: Mapped[dict | None] = mapped_column(JSONB)
    # For a rollback: the version it restored.
    restored_from_version: Mapped[int | None] = mapped_column(Integer)
    # Pinned releases are never cleaned up by the retention policy.
    pinned: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False,
                                         server_default=text("false"))
    # When the retention policy removed this release's image (and source); it
    # can no longer be rolled back to.
    pruned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    site = relationship("Site", back_populates="deployments")
