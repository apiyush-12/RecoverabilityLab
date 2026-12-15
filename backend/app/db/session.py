"""SQLite control plane database session management."""
from __future__ import annotations

import os
from collections.abc import Iterator

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import Session, sessionmaker

from app.config import get_settings


def _ensure_sqlite_directory(url: str) -> None:
    """Create the parent directory of a SQLite database file when needed."""
    parsed = make_url(url)
    if not parsed.drivername.startswith("sqlite"):
        return
    if not parsed.database or parsed.database == ":memory:":
        return
    directory = os.path.dirname(os.path.abspath(parsed.database))
    if directory:
        os.makedirs(directory, exist_ok=True)


_settings = get_settings()
_ensure_sqlite_directory(_settings.control_plane_database_url)

engine: Engine = create_engine(
    _settings.control_plane_database_url,
    connect_args={"check_same_thread": False, "timeout": 15}
    if _settings.control_plane_database_url.startswith("sqlite")
    else {},
    future=True,
)


@event.listens_for(engine, "connect")
def _configure_sqlite(dbapi_connection, _record) -> None:
    """Enable WAL and foreign keys for durable, concurrent-friendly access."""
    if not _settings.control_plane_database_url.startswith("sqlite"):
        return
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA journal_mode=WAL")
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.execute("PRAGMA busy_timeout=15000")
    cursor.close()


SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, future=True)


def get_db() -> Iterator[Session]:
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()
