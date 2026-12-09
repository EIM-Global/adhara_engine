"""
Storage — persistent data for site containers.

StorageConnection: a place data lives, defined once per workspace (or tenant-wide,
shared by every workspace) and mounted into any number of sites:

  volume     a Docker volume managed by the engine (survives redeploys)
  host_path  a directory on the engine host (platform admins; allow-listed roots)
  s3         an S3 bucket — AWS or any S3-compatible service (MinIO, R2, Wasabi...)
  gcs        a Google Cloud Storage bucket

Credentials (S3 keys, GCS service-account JSON) are encrypted at rest with
ENGINE_SECRET_KEY and never returned by the API.

SiteMount: one connection attached to one site, at a path in the container
(mode "mount") or as credentials in env vars for the app's SDK (mode "env",
buckets only). Mounts are applied on the next deploy or restart.
"""

import uuid
from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, String, Text, func, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base


class StorageConnection(Base):
    __tablename__ = "storage_connections"
    __table_args__ = (
        Index("uq_storage_workspace_name", "workspace_id", "name", unique=True,
              postgresql_where=text("workspace_id IS NOT NULL")),
        Index("uq_storage_tenant_name", "tenant_id", "name", unique=True,
              postgresql_where=text("workspace_id IS NULL")),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True)
    # NULL = shared by every workspace of the tenant
    workspace_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=True, index=True)
    name: Mapped[str] = mapped_column(String(63), nullable=False)  # slug, e.g. "uploads"
    kind: Mapped[str] = mapped_column(String(16), nullable=False)  # volume | host_path | s3 | gcs
    description: Mapped[str | None] = mapped_column(String(255))
    # Non-secret settings: bucket, prefix, region, endpoint, provider, path...
    config: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    # Encrypted JSON of secret settings (access keys, service-account JSON)
    secret_encrypted: Mapped[str | None] = mapped_column(Text)

    last_check_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_check_ok: Mapped[bool | None] = mapped_column(Boolean)
    last_check_message: Mapped[str | None] = mapped_column(Text)

    created_by: Mapped[str | None] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    mounts = relationship("SiteMount", back_populates="storage", passive_deletes=True)


class SiteMount(Base):
    __tablename__ = "site_mounts"
    __table_args__ = (
        Index("uq_site_mount_path", "site_id", "mount_path", unique=True),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    site_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("sites.id", ondelete="CASCADE"), nullable=False, index=True)
    storage_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("storage_connections.id"),
        nullable=False, index=True)
    # "mount": files at mount_path; "env": bucket credentials in env vars (s3/gcs only)
    mode: Mapped[str] = mapped_column(String(8), nullable=False, default="mount")
    # Absolute path in the container (mode "mount"); for "env" a unique label path
    mount_path: Mapped[str] = mapped_column(String(255), nullable=False)
    # Folder / key prefix inside the storage, relative ("" = the whole storage)
    sub_path: Mapped[str] = mapped_column(String(255), nullable=False, default="", server_default="")
    read_only: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False,
                                            server_default=text("false"))
    # Env var prefix for mode "env" (and the path vars of mode "mount"), e.g. STORAGE_UPLOADS
    env_prefix: Mapped[str | None] = mapped_column(String(63))
    # Mode "env": also set the SDK's standard variables (AWS_* / GOOGLE_APPLICATION_CREDENTIALS)
    standard_env: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False,
                                               server_default=text("false"))
    created_by: Mapped[str | None] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    storage = relationship("StorageConnection", back_populates="mounts")
