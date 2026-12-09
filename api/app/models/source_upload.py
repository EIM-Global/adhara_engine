"""
SourceUpload model — a source archive pushed directly to the engine.

Lets a client (CLI, MCP server, AI agent) ship code without a git repo or
registry: the archive is stored here, and the pipeline extracts it into a
working directory before the build stage. It is kept in Postgres so the API
and worker containers both see it without a shared volume; size limits in
app.services.source_uploads keep it to "small program" scale.

A site with source_type="upload" deploys the upload named by
site.source_url ("upload:<id>"); jobs reference one by job.upload_id.
"""

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, LargeBinary, String, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, deferred, mapped_column

from app.core.database import Base


class SourceUpload(Base):
    __tablename__ = "source_uploads"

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
    # Null for uploads that belong to a job rather than a site
    site_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("sites.id", ondelete="CASCADE"),
        index=True,
    )

    digest: Mapped[str] = mapped_column(String(64), nullable=False)  # sha256 of archive
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    file_count: Mapped[int] = mapped_column(Integer, nullable=False)
    # Normalised gzip-compressed tar. Deferred so listing uploads never loads blobs.
    archive: Mapped[bytes] = deferred(mapped_column(LargeBinary, nullable=False))

    created_by: Mapped[str | None] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    @property
    def ref(self) -> str:
        """Value stored in site.source_url / pipeline git_ref."""
        return f"upload:{self.id}"
