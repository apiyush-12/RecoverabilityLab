"""Real connectivity probes against configured development resources.

Every function here performs an actual network/database operation. No probe
returns a simulated success. Failures are reported with a sanitized message
that never contains credentials.
"""
from __future__ import annotations

import logging
import time
from typing import Any

import boto3
import httpx
from botocore.client import Config
from botocore.exceptions import BotoCoreError, ClientError
from sqlalchemy import create_engine, text
from sqlalchemy.exc import SQLAlchemyError

from app.config import (
    DatabaseConnection,
    StorageConnection,
    get_settings,
    get_storage_registry,
)
from app.schemas.application import CheckResult

logger = logging.getLogger("control_plane.probes")


def _sanitize(exc: BaseException) -> str:
    """Produce a short error description without leaking connection strings."""
    message = str(exc).split("\n")[0]
    for secret in _collect_secrets():
        if secret:
            message = message.replace(secret, "[REDACTED]")
    return message[:300] if message else exc.__class__.__name__


def _collect_secrets() -> list[str]:
    s = get_settings()
    return [
        s.demo_postgres_password,
        s.demo_s3_secret_key,
        s.demo_s3_access_key,
        s.backup_s3_secret_key,
        s.backup_s3_access_key,
        s.demo_app_internal_token,
    ]


def _build_s3_client(connection: StorageConnection):
    timeout = get_settings().probe_timeout_seconds
    return boto3.client(
        "s3",
        endpoint_url=connection.endpoint_url,
        aws_access_key_id=connection.access_key,
        aws_secret_access_key=connection.secret_key,
        region_name=connection.region,
        config=Config(
            signature_version="s3v4",
            s3={"addressing_style": "path"},
            retries={"max_attempts": 1, "mode": "standard"},
            connect_timeout=timeout,
            read_timeout=timeout,
        ),
    )


def check_postgres(connection: DatabaseConnection) -> CheckResult:
    """Execute a lightweight ``SELECT 1`` against the configured database."""
    started = time.perf_counter()
    engine = create_engine(
        connection.sqlalchemy_url,
        connect_args={"connect_timeout": int(get_settings().probe_timeout_seconds)},
        pool_pre_ping=False,
    )
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        elapsed = (time.perf_counter() - started) * 1000
        return CheckResult(
            name="postgresql",
            status="healthy",
            detail=f"SELECT 1 succeeded against {connection.host}:{connection.port}/{connection.database}",
            latency_ms=round(elapsed, 2),
        )
    except SQLAlchemyError as exc:
        logger.error(
            "PostgreSQL connectivity check failed",
            extra={"context": {"connection_ref": connection.ref, "error": _sanitize(exc)}},
        )
        return CheckResult(
            name="postgresql",
            status="unhealthy",
            detail=_sanitize(exc),
            latency_ms=round((time.perf_counter() - started) * 1000, 2),
        )
    finally:
        engine.dispose()


def check_object_storage(connection: StorageConnection, bucket: str) -> CheckResult:
    """Perform an authorized bucket access operation (HeadBucket + ListObjectsV2)."""
    started = time.perf_counter()
    client = _build_s3_client(connection)
    try:
        client.head_bucket(Bucket=bucket)
        listing: dict[str, Any] = client.list_objects_v2(Bucket=bucket, MaxKeys=1)
        elapsed = (time.perf_counter() - started) * 1000
        return CheckResult(
            name="object_storage",
            status="healthy",
            detail=(
                f"Bucket '{bucket}' reachable at {connection.endpoint_url} "
                f"(KeyCount={listing.get('KeyCount', 0)})"
            ),
            latency_ms=round(elapsed, 2),
        )
    except (ClientError, BotoCoreError) as exc:
        logger.error(
            "Object storage connectivity check failed",
            extra={
                "context": {
                    "connection_ref": connection.ref,
                    "bucket": bucket,
                    "error": _sanitize(exc),
                }
            },
        )
        return CheckResult(
            name="object_storage",
            status="unhealthy",
            detail=_sanitize(exc),
            latency_ms=round((time.perf_counter() - started) * 1000, 2),
        )


def check_http_health(url: str, name: str = "application_health") -> CheckResult:
    """Query an allowlisted health endpoint."""
    started = time.perf_counter()
    timeout = get_settings().probe_timeout_seconds
    try:
        response = httpx.get(url, timeout=timeout)
        elapsed = round((time.perf_counter() - started) * 1000, 2)
        if response.status_code >= 400:
            logger.error(
                "Application health check returned an error status",
                extra={"context": {"url": url, "status_code": response.status_code}},
            )
            return CheckResult(
                name=name,
                status="unhealthy",
                detail=f"HTTP {response.status_code} from {url}",
                latency_ms=elapsed,
            )
        reported = ""
        try:
            payload = response.json()
            if isinstance(payload, dict) and "status" in payload:
                reported = f" reporting status '{payload['status']}'"
                if payload["status"] != "healthy":
                    return CheckResult(
                        name=name,
                        status="unhealthy",
                        detail=f"{url}{reported}",
                        latency_ms=elapsed,
                    )
        except ValueError:
            pass
        return CheckResult(
            name=name,
            status="healthy",
            detail=f"HTTP {response.status_code} from {url}{reported}",
            latency_ms=elapsed,
        )
    except httpx.HTTPError as exc:
        logger.error(
            "Application health check failed",
            extra={"context": {"url": url, "error": _sanitize(exc)}},
        )
        return CheckResult(
            name=name,
            status="unhealthy",
            detail=_sanitize(exc),
            latency_ms=round((time.perf_counter() - started) * 1000, 2),
        )


def check_control_database(engine) -> CheckResult:
    """Execute ``SELECT 1`` against the SQLite control plane database."""
    started = time.perf_counter()
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return CheckResult(
            name="control_database",
            status="healthy",
            detail="SQLite control plane database responded to SELECT 1",
            latency_ms=round((time.perf_counter() - started) * 1000, 2),
        )
    except SQLAlchemyError as exc:
        logger.error(
            "Control plane database health check failed",
            extra={"context": {"error": _sanitize(exc)}},
        )
        return CheckResult(
            name="control_database",
            status="unhealthy",
            detail=_sanitize(exc),
            latency_ms=round((time.perf_counter() - started) * 1000, 2),
        )


def default_storage_connection() -> StorageConnection:
    return get_storage_registry()["demo_s3"]
