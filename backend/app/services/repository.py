"""Backup repository access.

The repository is a dedicated S3-compatible bucket, separate from any source
application bucket, reached with its own scoped credentials. It is logical
separation for the MVP — it is not immutable, off-site or WORM storage, and
nothing here should be described as such.
"""
from __future__ import annotations

import json
import logging
from functools import lru_cache
from pathlib import Path
from typing import Any, BinaryIO

import boto3
from botocore.client import Config
from botocore.exceptions import BotoCoreError, ClientError

from app.config import get_backup_repository, get_settings

logger = logging.getLogger("control_plane.repository")

DATABASE_ARCHIVE_NAME = "database.dump"
MANIFEST_NAME = "manifest.json"
CHECKSUMS_NAME = "checksums.json"
OBJECTS_PREFIX = "objects"


class RepositoryError(RuntimeError):
    """Raised when a backup repository operation fails."""


class BackupAlreadyExistsError(RepositoryError):
    """Raised when a backup prefix is already occupied.

    Backup packages are immutable once written; refusing to reuse a prefix
    prevents an accidental overwrite of an existing recovery point.
    """


def backup_prefix(application_id: str, backup_id: str) -> str:
    """Repository prefix for one backup package (no trailing slash)."""
    return f"applications/{application_id}/{backup_id}"


def database_archive_key(application_id: str, backup_id: str) -> str:
    return f"{backup_prefix(application_id, backup_id)}/{DATABASE_ARCHIVE_NAME}"


def object_backup_key(application_id: str, backup_id: str, source_key: str) -> str:
    """Destination key for a source object, preserving its original key.

    ``company-invoices/invoices/INV-001.pdf`` becomes
    ``applications/<app>/<backup>/objects/invoices/INV-001.pdf``.
    """
    normalized = source_key.lstrip("/")
    return f"{backup_prefix(application_id, backup_id)}/{OBJECTS_PREFIX}/{normalized}"


def manifest_key(application_id: str, backup_id: str) -> str:
    return f"{backup_prefix(application_id, backup_id)}/{MANIFEST_NAME}"


def checksums_key(application_id: str, backup_id: str) -> str:
    return f"{backup_prefix(application_id, backup_id)}/{CHECKSUMS_NAME}"


@lru_cache(maxsize=1)
def get_repository_client():
    connection = get_backup_repository()
    settings = get_settings()
    return boto3.client(
        "s3",
        endpoint_url=connection.endpoint_url,
        aws_access_key_id=connection.access_key,
        aws_secret_access_key=connection.secret_key,
        region_name=connection.region,
        config=Config(
            signature_version="s3v4",
            s3={"addressing_style": "path"},
            retries={"max_attempts": 3, "mode": "standard"},
            connect_timeout=10,
            read_timeout=max(60, settings.pg_dump_timeout_seconds // 10),
        ),
    )


def repository_bucket() -> str:
    return get_backup_repository().default_bucket


def ensure_repository_bucket() -> None:
    """Create the repository bucket if it is missing. Safe to repeat."""
    client = get_repository_client()
    bucket = repository_bucket()
    try:
        client.head_bucket(Bucket=bucket)
        return
    except ClientError as exc:
        status = exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
        if status not in (403, 404):
            raise RepositoryError(f"cannot inspect backup repository bucket '{bucket}'") from exc
    try:
        client.create_bucket(Bucket=bucket)
        logger.info("Created backup repository bucket", extra={"context": {"bucket": bucket}})
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code")
        if code not in ("BucketAlreadyOwnedByYou", "BucketAlreadyExists"):
            raise RepositoryError(f"cannot create backup repository bucket '{bucket}'") from exc


def assert_prefix_unused(application_id: str, backup_id: str) -> None:
    """Refuse to write into a prefix that already holds objects."""
    client = get_repository_client()
    prefix = backup_prefix(application_id, backup_id) + "/"
    try:
        response = client.list_objects_v2(
            Bucket=repository_bucket(), Prefix=prefix, MaxKeys=1
        )
    except (ClientError, BotoCoreError) as exc:
        raise RepositoryError("cannot inspect the backup repository") from exc
    if response.get("KeyCount", 0) > 0:
        raise BackupAlreadyExistsError(
            f"backup package '{prefix}' already exists in the repository; refusing to overwrite"
        )


def upload_file(local_path: str | Path, key: str, content_type: str | None = None) -> None:
    """Upload a local file. Boto3 streams and multiparts this automatically."""
    extra: dict[str, Any] = {}
    if content_type:
        extra["ContentType"] = content_type
    try:
        get_repository_client().upload_file(
            Filename=str(local_path), Bucket=repository_bucket(), Key=key, ExtraArgs=extra or None
        )
    except (ClientError, BotoCoreError) as exc:
        raise RepositoryError(f"failed to upload '{key}' to the backup repository") from exc


def upload_fileobj(stream: BinaryIO, key: str, content_type: str | None = None) -> None:
    extra: dict[str, Any] = {}
    if content_type:
        extra["ContentType"] = content_type
    try:
        get_repository_client().upload_fileobj(
            Fileobj=stream, Bucket=repository_bucket(), Key=key, ExtraArgs=extra or None
        )
    except (ClientError, BotoCoreError) as exc:
        raise RepositoryError(f"failed to upload '{key}' to the backup repository") from exc


def put_json(key: str, payload: dict[str, Any]) -> int:
    """Store a JSON document and return the number of bytes written."""
    body = json.dumps(payload, indent=2, sort_keys=False).encode("utf-8")
    try:
        get_repository_client().put_object(
            Bucket=repository_bucket(), Key=key, Body=body, ContentType="application/json"
        )
    except (ClientError, BotoCoreError) as exc:
        raise RepositoryError(f"failed to store '{key}' in the backup repository") from exc
    return len(body)


def get_json(key: str) -> dict[str, Any]:
    try:
        response = get_repository_client().get_object(Bucket=repository_bucket(), Key=key)
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code")
        if code in ("NoSuchKey", "404", "NoSuchBucket"):
            raise FileNotFoundError(key) from exc
        raise RepositoryError(f"failed to read '{key}' from the backup repository") from exc
    except BotoCoreError as exc:
        raise RepositoryError(f"failed to read '{key}' from the backup repository") from exc
    try:
        return json.loads(response["Body"].read().decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise RepositoryError(f"'{key}' is not valid JSON") from exc


def list_package_objects(application_id: str, backup_id: str) -> list[dict[str, Any]]:
    """List everything currently stored under a backup package prefix."""
    client = get_repository_client()
    prefix = backup_prefix(application_id, backup_id) + "/"
    contents: list[dict[str, Any]] = []
    try:
        paginator = client.get_paginator("list_objects_v2")
        for page in paginator.paginate(Bucket=repository_bucket(), Prefix=prefix):
            for item in page.get("Contents", []):
                contents.append({"key": item["Key"], "size_bytes": item["Size"]})
    except (ClientError, BotoCoreError) as exc:
        raise RepositoryError("cannot list the backup package") from exc
    return contents
