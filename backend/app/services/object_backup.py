"""Object storage backup engine.

Copies every object from a protected application's source bucket into the
backup repository, preserving the original key. Each object is streamed to a
temporary file so arbitrarily large objects never have to fit in memory, and
its SHA-256 is computed from the bytes actually read — never from an ETag.

Source objects are only ever read. Nothing here writes to or deletes from the
source bucket.
"""
from __future__ import annotations

import logging
import tempfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import boto3
from botocore.client import Config
from botocore.exceptions import BotoCoreError, ClientError

from app.config import StorageConnection, get_settings
from app.services import repository
from app.services.checksums import sha256_of_file

logger = logging.getLogger("control_plane.object_backup")

DEFAULT_CONTENT_TYPE = "application/octet-stream"


class ObjectBackupError(RuntimeError):
    """Raised when one or more source objects could not be backed up."""


@dataclass(frozen=True)
class BackedUpObject:
    source_key: str
    backup_key: str
    size_bytes: int
    content_type: str
    sha256: str
    version_id: str | None = None


@dataclass
class ObjectBackupResult:
    objects: list[BackedUpObject] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def total_size_bytes(self) -> int:
        return sum(item.size_bytes for item in self.objects)

    @property
    def file_count(self) -> int:
        return len(self.objects)


def build_source_client(connection: StorageConnection):
    """A read-oriented client for the protected application's bucket."""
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
            read_timeout=120,
        ),
    )


def iter_source_objects(client, bucket: str) -> Iterator[dict[str, Any]]:
    """Yield every object in the bucket, handling pagination.

    An empty bucket simply yields nothing.
    """
    paginator = client.get_paginator("list_objects_v2")
    for page in paginator.paginate(Bucket=bucket):
        for item in page.get("Contents", []):
            # Directory placeholder keys carry no content.
            if item["Key"].endswith("/") and item["Size"] == 0:
                continue
            yield item


def back_up_objects(
    connection: StorageConnection,
    source_bucket: str,
    application_id: str,
    backup_id: str,
    *,
    work_dir: Path,
    progress: Callable[[int, str], None] | None = None,
) -> ObjectBackupResult:
    """Copy every source object into the backup repository.

    Raises :class:`ObjectBackupError` if any object fails to copy, so a
    backup can never be reported successful while objects are missing.
    """
    settings = get_settings()
    client = build_source_client(connection)
    result = ObjectBackupResult()
    failures: list[str] = []

    try:
        listing = list(iter_source_objects(client, source_bucket))
    except (ClientError, BotoCoreError) as exc:
        raise ObjectBackupError(
            f"cannot list objects in source bucket '{source_bucket}'"
        ) from exc

    if not listing:
        logger.warning(
            "Source bucket contains no objects",
            extra={"context": {"bucket": source_bucket, "backup_id": backup_id}},
        )
        result.warnings.append(f"source bucket '{source_bucket}' contained no objects")
        return result

    work_dir.mkdir(parents=True, exist_ok=True)

    for index, item in enumerate(listing, start=1):
        source_key = item["Key"]
        try:
            backed_up = _copy_one_object(
                client,
                source_bucket,
                source_key,
                application_id,
                backup_id,
                work_dir,
                settings.transfer_chunk_bytes,
            )
        except (ClientError, BotoCoreError, OSError, repository.RepositoryError) as exc:
            logger.error(
                "Object backup failed",
                extra={
                    "context": {
                        "backup_id": backup_id,
                        "source_key": source_key,
                        "error": type(exc).__name__,
                    }
                },
            )
            failures.append(source_key)
            continue

        result.objects.append(backed_up)
        if backed_up.size_bytes != item["Size"]:
            result.warnings.append(
                f"object '{source_key}' changed size during capture "
                f"(listed {item['Size']}, copied {backed_up.size_bytes})"
            )
        if progress is not None:
            progress(index, source_key)

    if failures:
        raise ObjectBackupError(
            f"{len(failures)} of {len(listing)} object(s) could not be backed up: "
            f"{', '.join(failures[:5])}" + (" …" if len(failures) > 5 else "")
        )

    return result


def _copy_one_object(
    client,
    source_bucket: str,
    source_key: str,
    application_id: str,
    backup_id: str,
    work_dir: Path,
    chunk_bytes: int,
) -> BackedUpObject:
    """Download one object to a temp file, hash it, and upload it."""
    head = client.head_object(Bucket=source_bucket, Key=source_key)
    content_type = head.get("ContentType") or DEFAULT_CONTENT_TYPE
    version_id = head.get("VersionId")

    extra_args = {"VersionId": version_id} if version_id else None

    handle = tempfile.NamedTemporaryFile(dir=work_dir, delete=False, suffix=".obj")
    temp_path = Path(handle.name)
    try:
        with handle:
            client.download_fileobj(
                Bucket=source_bucket,
                Key=source_key,
                Fileobj=handle,
                ExtraArgs=extra_args,
            )
        digest, size = sha256_of_file(temp_path, chunk_bytes)
        backup_key = repository.object_backup_key(application_id, backup_id, source_key)
        repository.upload_file(temp_path, backup_key, content_type=content_type)
    finally:
        try:
            temp_path.unlink(missing_ok=True)
        except OSError:
            logger.warning("Could not remove temporary object file")

    return BackedUpObject(
        source_key=source_key,
        backup_key=backup_key,
        size_bytes=size,
        content_type=content_type,
        sha256=digest,
        version_id=version_id,
    )
