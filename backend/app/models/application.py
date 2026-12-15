"""Control plane model for a registered protected application."""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import DateTime, Index, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base

ENVIRONMENTS = ("development", "staging", "production")
CRITICALITIES = ("low", "medium", "high", "critical")
DATABASE_TYPES = ("postgresql",)
STORAGE_TYPES = ("s3_compatible",)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Application(Base):
    """A registered application that RecoverabilityLab protects.

    Only *references* to server-side configured connections are persisted.
    No database password or storage access key is ever stored here.
    """

    __tablename__ = "applications"

    application_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    environment: Mapped[str] = mapped_column(String(20), nullable=False)
    criticality: Mapped[str] = mapped_column(String(20), nullable=False)

    database_type: Mapped[str] = mapped_column(String(30), nullable=False)
    database_connection_ref: Mapped[str] = mapped_column(String(64), nullable=False)

    storage_type: Mapped[str] = mapped_column(String(30), nullable=False, default="s3_compatible")
    storage_connection_ref: Mapped[str] = mapped_column(String(64), nullable=False)
    storage_bucket: Mapped[str] = mapped_column(String(200), nullable=False)

    health_check_ref: Mapped[str] = mapped_column(String(128), nullable=False)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, onupdate=_utcnow
    )

    __table_args__ = (
        Index("ix_applications_name", "name"),
        Index("ix_applications_environment", "environment"),
    )
