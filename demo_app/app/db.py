"""Database engine/session wiring for the demo application."""
from __future__ import annotations

from collections.abc import Iterator

from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.config import get_settings
from app.models import Base

_settings = get_settings()

engine = create_engine(
    _settings.database_url,
    pool_pre_ping=True,
    future=True,
)

SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, future=True)


def create_schema() -> None:
    """Create the demo application tables if they do not already exist.

    The demo application owns a small, stable schema, so SQLAlchemy's
    ``create_all`` is sufficient and idempotent. Alembic is reserved for the
    RecoverabilityLab control plane database.
    """
    Base.metadata.create_all(bind=engine)


def get_db() -> Iterator[Session]:
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()
