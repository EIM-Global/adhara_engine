"""
RegistryCredential — login for a container registry (Docker Hub, GHCR, ECR,
GCR/Artifact Registry, a private registry...), used when the engine pulls an
image for a site, a rollback/restart, or a job.

Scope: workspace_id set = that workspace only; workspace_id NULL = every
workspace of the tenant. The most specific match wins. The password/token is
encrypted at rest with ENGINE_SECRET_KEY and never returned by the API.
"""

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, String, Text, func, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class RegistryCredential(Base):
    __tablename__ = "registry_credentials"
    __table_args__ = (
        # One login per registry per scope (NULL workspace = tenant-wide).
        Index("uq_registry_cred_workspace", "workspace_id", "registry", unique=True,
              postgresql_where=text("workspace_id IS NOT NULL")),
        Index("uq_registry_cred_tenant", "tenant_id", "registry", unique=True,
              postgresql_where=text("workspace_id IS NULL")),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True
    )
    workspace_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=True, index=True
    )
    registry: Mapped[str] = mapped_column(String(255), nullable=False)  # normalized host, e.g. ghcr.io
    username: Mapped[str] = mapped_column(String(255), nullable=False)
    password_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    created_by: Mapped[str | None] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
