"""Backup manifest and checksum document generation and validation.

The manifest is the record of what a backup package actually contains. It is
uploaded last, only after every other artifact is stored, so the presence of
a manifest is what distinguishes a complete recovery point from a partial
one.

Checksums record integrity, not authenticity. They detect corruption and
truncation; they do not protect against deliberate modification by someone
with write access to the repository.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from rlab_shared.manifest_schema import (
    MANIFEST_VERSION,
    SHA256_PATTERN,
    ManifestValidationError,
    UnsafeManifestPathError,
    validate_checksums_document,
    validate_manifest,
)

from app.services.object_backup import BackedUpObject
from app.services.pg_backup import DatabaseArchive
from app.services.repository import DATABASE_ARCHIVE_NAME

__all__ = [
    "MANIFEST_VERSION",
    "SHA256_PATTERN",
    "ManifestValidationError",
    "UnsafeManifestPathError",
    "build_checksums",
    "build_manifest",
    "utc_iso",
    "validate_checksums_document",
    "validate_manifest",
]


def utc_iso(value: datetime) -> str:
    """Render a timestamp as a UTC RFC 3339 string with a trailing Z.

    Naive datetimes are assumed to already be UTC, which is what every
    timestamp in this project is.
    """
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def build_manifest(
    *,
    backup_id: str,
    application_id: str,
    application_name: str,
    backup_type: str,
    trigger_type: str,
    consistency_mode: str,
    backup_method: str,
    started_at: datetime,
    completed_at: datetime,
    repository_bucket: str,
    repository_prefix: str,
    database_type: str,
    database_archive: DatabaseArchive,
    objects: list[BackedUpObject],
    warnings: list[str],
    application_criticality: str,
    application_schema_version: str | None,
) -> dict[str, Any]:
    """Assemble the manifest document from real captured values."""
    duration = max(0.0, (completed_at - started_at).total_seconds())
    object_bytes = sum(item.size_bytes for item in objects)

    return {
        "manifest_version": MANIFEST_VERSION,
        "backup_id": backup_id,
        "application_id": application_id,
        "application_name": application_name,
        "backup_type": backup_type,
        "trigger_type": trigger_type,
        "consistency_mode": consistency_mode,
        "backup_method": backup_method,
        "started_at": utc_iso(started_at),
        "completed_at": utc_iso(completed_at),
        "duration_seconds": round(duration, 3),
        "repository": {
            "bucket": repository_bucket,
            "prefix": repository_prefix,
        },
        "database": {
            "type": database_type,
            "archive": DATABASE_ARCHIVE_NAME,
            "format": "postgresql-custom",
            "size_bytes": database_archive.size_bytes,
            "sha256": database_archive.sha256,
            "server_version": database_archive.server_version,
        },
        "objects": [
            {
                "source_key": item.source_key,
                "backup_key": item.backup_key.removeprefix(f"{repository_prefix}/"),
                "size_bytes": item.size_bytes,
                "content_type": item.content_type,
                "sha256": item.sha256,
                **({"version_id": item.version_id} if item.version_id else {}),
            }
            for item in objects
        ],
        "application": {
            "criticality": application_criticality,
            "schema_version": application_schema_version,
        },
        "statistics": {
            "file_count": len(objects),
            "object_storage_size_bytes": object_bytes,
            "database_size_bytes": database_archive.size_bytes,
            "total_size_bytes": object_bytes + database_archive.size_bytes,
            "warning_count": len(warnings),
        },
        "warnings": warnings,
        "verification_status": "UNTESTED",
        "notes": (
            "Checksums establish integrity, not authenticity. A COMPLETED backup "
            "has not been restore-tested; verification is a separate process."
        ),
    }


def build_checksums(
    *, database_archive: DatabaseArchive, objects: list[BackedUpObject]
) -> dict[str, Any]:
    """Assemble checksums.json: one SHA-256 per stored artifact."""
    return {
        "algorithm": "sha256",
        "database": {
            "path": DATABASE_ARCHIVE_NAME,
            "sha256": database_archive.sha256,
            "size_bytes": database_archive.size_bytes,
        },
        "objects": {
            item.source_key: {"sha256": item.sha256, "size_bytes": item.size_bytes}
            for item in objects
        },
    }
