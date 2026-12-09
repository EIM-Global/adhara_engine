"""
PlatformSetting — engine-wide settings changed from the web UI (or the API)
without editing .env: the platform domain sites are served under, whether
they get HTTPS, the public IP used in DNS instructions, the registry host.

A row overrides the environment variable of the same name; deleting the row
falls back to the environment. Read through app.core.hostnames (cached).
"""

from datetime import datetime

from sqlalchemy import DateTime, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class PlatformSetting(Base):
    __tablename__ = "platform_settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(Text, nullable=False)
    updated_by: Mapped[str | None] = mapped_column(String(255), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
