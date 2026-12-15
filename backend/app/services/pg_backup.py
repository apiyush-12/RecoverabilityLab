"""PostgreSQL backup engine built on ``pg_dump``.

Produces a custom-format archive (``-F c``) so Phase 3 can restore it with
``pg_restore``. The password is passed through the environment, never on the
command line, and never appears in logs, API responses or error messages.
"""
from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from app.config import DatabaseConnection, get_settings
from app.services.checksums import sha256_of_file

logger = logging.getLogger("control_plane.pg_backup")


class DatabaseBackupError(RuntimeError):
    """Raised when the database archive could not be produced."""


@dataclass(frozen=True)
class DatabaseArchive:
    path: Path
    size_bytes: int
    sha256: str
    server_version: str | None


def _sanitize(text: str, connection: DatabaseConnection) -> str:
    """Strip anything secret from subprocess output before it is surfaced."""
    cleaned = text.strip()
    if connection.password:
        cleaned = cleaned.replace(connection.password, "[REDACTED]")
    # Defensive: remove any URL-embedded credentials that a tool might echo.
    cleaned = re.sub(r"://[^:/@\s]+:[^@/\s]+@", "://[REDACTED]@", cleaned)
    return cleaned[:1000]


def _subprocess_env(connection: DatabaseConnection) -> dict[str, str]:
    env = os.environ.copy()
    env["PGPASSWORD"] = connection.password
    env.setdefault("PGCONNECT_TIMEOUT", "10")
    return env


def pg_dump_available(pg_dump_path: str | None = None) -> str | None:
    """Return the resolved pg_dump executable path, or None if absent."""
    path = pg_dump_path or get_settings().pg_dump_path
    return shutil.which(path)


def read_server_version(connection: DatabaseConnection) -> str | None:
    """Best-effort read of the source server version for the manifest."""
    try:
        from sqlalchemy import create_engine, text

        engine = create_engine(
            connection.sqlalchemy_url, connect_args={"connect_timeout": 10}, pool_pre_ping=False
        )
        try:
            with engine.connect() as conn:
                return str(conn.execute(text("SHOW server_version")).scalar_one())
        finally:
            engine.dispose()
    except Exception:  # noqa: BLE001 - version is optional metadata
        logger.warning("Could not read PostgreSQL server version for the manifest")
        return None


def build_pg_dump_command(
    connection: DatabaseConnection, destination: Path, pg_dump_path: str
) -> list[str]:
    """Build the pg_dump argument list.

    Returned as a list and executed without a shell, so no value in the
    connection configuration can be interpreted as shell syntax.
    """
    return [
        pg_dump_path,
        f"--host={connection.host}",
        f"--port={connection.port}",
        f"--username={connection.username}",
        f"--dbname={connection.database}",
        "--format=custom",
        "--no-owner",
        "--no-acl",
        "--no-password",
        f"--file={destination}",
    ]


def create_database_archive(
    connection: DatabaseConnection,
    destination: Path,
    *,
    timeout_seconds: int | None = None,
) -> DatabaseArchive:
    """Run pg_dump and return the archive's size and SHA-256.

    Raises :class:`DatabaseBackupError` on any failure. A partially written
    archive is removed so it can never be mistaken for a usable one.
    """
    settings = get_settings()
    timeout = timeout_seconds or settings.pg_dump_timeout_seconds
    resolved = pg_dump_available(settings.pg_dump_path)
    if resolved is None:
        raise DatabaseBackupError(
            f"pg_dump executable '{settings.pg_dump_path}' was not found on PATH"
        )

    destination.parent.mkdir(parents=True, exist_ok=True)
    command = build_pg_dump_command(connection, destination, resolved)

    try:
        completed = subprocess.run(  # noqa: S603 - argv list, shell=False
            command,
            env=_subprocess_env(connection),
            capture_output=True,
            text=True,
            timeout=timeout,
            shell=False,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        _remove_partial(destination)
        raise DatabaseBackupError(f"pg_dump timed out after {timeout}s") from exc
    except OSError as exc:
        _remove_partial(destination)
        raise DatabaseBackupError(f"pg_dump could not be executed: {exc.strerror}") from exc

    if completed.returncode != 0:
        detail = _sanitize(completed.stderr or completed.stdout or "", connection)
        _remove_partial(destination)
        logger.error(
            "pg_dump failed",
            extra={
                "context": {
                    "exit_code": completed.returncode,
                    "host": connection.host,
                    "database": connection.database,
                    "error": detail,
                }
            },
        )
        raise DatabaseBackupError(f"pg_dump exited with code {completed.returncode}: {detail}")

    if not destination.exists() or destination.stat().st_size == 0:
        _remove_partial(destination)
        raise DatabaseBackupError("pg_dump reported success but produced no archive")

    digest, size = sha256_of_file(destination, settings.transfer_chunk_bytes)
    logger.info(
        "Database archive created",
        extra={
            "context": {
                "database": connection.database,
                "size_bytes": size,
                "sha256": digest,
            }
        },
    )
    return DatabaseArchive(
        path=destination,
        size_bytes=size,
        sha256=digest,
        server_version=read_server_version(connection),
    )


def _remove_partial(destination: Path) -> None:
    try:
        if destination.exists():
            destination.unlink()
    except OSError:
        logger.warning("Could not remove partial database archive")
