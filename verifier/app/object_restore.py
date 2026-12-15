"""Feature 5: restore backed-up objects into an isolated recovery bucket.

Each run gets its own generated bucket on the recovery storage instance, and
objects are restored under their **original source keys**. That combination
is deliberate:

* Original keys mean level 4 and level 5 exercise the real production lookup
  path. An ``invoices.file_key`` that cannot be resolved is then a genuine
  application-level recovery failure, not an artifact of renaming.
* A dedicated generated bucket means cleanup is scoped by construction. The
  bucket name must match ``rlab-recovery-<32 hex>``, so no deletion can reach
  another run -- and the verifier holds no production storage credentials at
  all, so it cannot reach production even in principle.
"""
from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass, field
from typing import Any

import boto3
from botocore.client import Config
from botocore.exceptions import BotoCoreError, ClientError

from rlab_shared.checksums import digests_match, sha256_of_chunks, sha256_of_file

from app import repository
from app.config import get_settings
from app.results import InfrastructureFailure, VerificationFailure
from app.safety import assert_safe_recovery_bucket, sanitize

FAILURE_OBJECT_RESTORE_FAILED = "OBJECT_RESTORE_FAILED"
FAILURE_INFRA_RECOVERY_STORAGE = "INFRA_RECOVERY_STORAGE_UNAVAILABLE"
FAILURE_INFRA_REPOSITORY = "INFRA_REPOSITORY_UNAVAILABLE"


@dataclass
class RestoredObject:
    source_key: str
    recovery_key: str
    size_bytes: int
    sha256: str
    content_type: str | None


@dataclass
class ObjectRestoreResult:
    restored: list[RestoredObject] = field(default_factory=list)
    # Per-object problems. Each one is a finding about the backup, not about
    # the lab -- infrastructure trouble raises instead of landing here.
    problems: list[str] = field(default_factory=list)
    bytes_restored: int = 0

    @property
    def count(self) -> int:
        return len(self.restored)

    def keys(self) -> set[str]:
        return {item.source_key for item in self.restored}

    def sizes(self) -> dict[str, int]:
        return {item.source_key: item.size_bytes for item in self.restored}


def build_recovery_client():
    s = get_settings()
    return boto3.client(
        "s3",
        endpoint_url=s.recovery_s3_endpoint_url,
        region_name=s.recovery_s3_region,
        aws_access_key_id=s.recovery_s3_access_key,
        aws_secret_access_key=s.recovery_s3_secret_key,
        config=Config(
            signature_version="s3v4",
            s3={"addressing_style": "path"},
            retries={"max_attempts": 3, "mode": "standard"},
        ),
    )


def recovery_storage_reachable(client=None) -> bool:
    """Readiness probe run before a verification commits to any work."""
    client = client or build_recovery_client()
    try:
        client.list_buckets()
        return True
    except (ClientError, BotoCoreError):
        return False


def create_recovery_bucket(client, bucket: str) -> None:
    """Create this run's dedicated bucket on the recovery storage instance."""
    assert_safe_recovery_bucket(bucket)
    try:
        client.create_bucket(Bucket=bucket)
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code", "")
        if code not in ("BucketAlreadyOwnedByYou", "BucketAlreadyExists"):
            raise InfrastructureFailure(
                FAILURE_INFRA_RECOVERY_STORAGE,
                f"Could not create the isolated recovery bucket: {sanitize(exc, limit=300)}",
            ) from exc
    except BotoCoreError as exc:
        raise InfrastructureFailure(
            FAILURE_INFRA_RECOVERY_STORAGE,
            f"Recovery object storage is unreachable: {sanitize(exc, limit=300)}",
        ) from exc


def restore_objects(
    *,
    source_client,
    recovery_client,
    repository_bucket: str,
    objects: dict[str, dict[str, Any]],
    recovery_bucket: str,
    work_dir: str,
) -> ObjectRestoreResult:
    """Copy every backed-up object into the recovery bucket, verifying as it goes.

    Each object is streamed to a temporary file, hashed, uploaded, then read
    back from the recovery bucket and hashed again. The read-back is the
    point: an upload that silently truncated would otherwise be
    indistinguishable from a successful restore.
    """
    assert_safe_recovery_bucket(recovery_bucket)
    settings = get_settings()
    result = ObjectRestoreResult()
    os.makedirs(work_dir, exist_ok=True)

    for source_key, entry in sorted(objects.items()):
        backup_key = entry["backup_key"]
        expected_digest = entry["sha256"]
        expected_size = int(entry.get("size_bytes") or 0)

        handle, temp_path = tempfile.mkstemp(dir=work_dir, suffix=".obj")
        os.close(handle)
        try:
            try:
                with open(temp_path, "wb") as fh:
                    written = repository.download_to_file(
                        source_client,
                        repository_bucket,
                        backup_key,
                        fh,
                        settings.transfer_chunk_bytes,
                    )
            except repository.ArtifactMissingError:
                result.problems.append(f"{source_key}: missing from the backup package")
                continue
            except repository.RepositoryError as exc:
                raise InfrastructureFailure(
                    FAILURE_INFRA_REPOSITORY,
                    f"The backup repository became unreadable: {sanitize(exc, limit=300)}",
                ) from exc

            if expected_size and written != expected_size:
                result.problems.append(
                    f"{source_key}: expected {expected_size} bytes, downloaded {written}"
                )
                continue

            actual_digest, _ = sha256_of_file(
                temp_path, chunk_bytes=settings.transfer_chunk_bytes
            )
            if not digests_match(expected_digest, actual_digest):
                result.problems.append(
                    f"{source_key}: content digest {actual_digest} does not match "
                    f"the recorded {expected_digest}"
                )
                continue

            extra: dict[str, Any] = {}
            if entry.get("content_type"):
                extra["ContentType"] = entry["content_type"]
            try:
                with open(temp_path, "rb") as fh:
                    recovery_client.upload_fileobj(
                        fh, recovery_bucket, source_key, ExtraArgs=extra or None
                    )
            except (ClientError, BotoCoreError) as exc:
                raise InfrastructureFailure(
                    FAILURE_INFRA_RECOVERY_STORAGE,
                    f"Could not write to recovery object storage: {sanitize(exc, limit=300)}",
                ) from exc

            readback = read_back_digest(recovery_client, recovery_bucket, source_key)
            if not digests_match(actual_digest, readback):
                result.problems.append(
                    f"{source_key}: the object read back from the recovery bucket does "
                    "not match what was written"
                )
                continue

            result.restored.append(
                RestoredObject(
                    source_key=source_key,
                    recovery_key=source_key,
                    size_bytes=written,
                    sha256=actual_digest,
                    content_type=entry.get("content_type"),
                )
            )
            result.bytes_restored += written
        finally:
            try:
                os.unlink(temp_path)
            except OSError:
                pass

    return result


def read_back_digest(client, bucket: str, key: str) -> str:
    settings = get_settings()
    try:
        body = client.get_object(Bucket=bucket, Key=key)["Body"]
    except (ClientError, BotoCoreError) as exc:
        raise InfrastructureFailure(
            FAILURE_INFRA_RECOVERY_STORAGE,
            f"Could not read back a restored object: {sanitize(exc, limit=300)}",
        ) from exc

    def chunks():
        while True:
            chunk = body.read(settings.transfer_chunk_bytes)
            if not chunk:
                break
            yield chunk

    digest, _size = sha256_of_chunks(chunks())
    return digest


def delete_recovery_bucket(client, bucket: str) -> int:
    """Empty and remove one run's bucket. Returns objects removed.

    The name check is the whole safety story. This function cannot be pointed
    at a production bucket, because the name must match the generated
    pattern -- and the recovery client has no production credentials anyway.
    """
    assert_safe_recovery_bucket(bucket)
    removed = 0
    try:
        paginator = client.get_paginator("list_objects_v2")
        for page in paginator.paginate(Bucket=bucket):
            batch = [{"Key": item["Key"]} for item in page.get("Contents", []) or []]
            if not batch:
                continue
            client.delete_objects(Bucket=bucket, Delete={"Objects": batch})
            removed += len(batch)
        client.delete_bucket(Bucket=bucket)
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code", "")
        if code in ("NoSuchBucket", "404", "NotFound"):
            return removed
        raise InfrastructureFailure(
            FAILURE_INFRA_RECOVERY_STORAGE,
            f"Could not clean up the recovery bucket: {sanitize(exc, limit=300)}",
        ) from exc
    except BotoCoreError as exc:
        raise InfrastructureFailure(
            FAILURE_INFRA_RECOVERY_STORAGE,
            f"Could not clean up the recovery bucket: {sanitize(exc, limit=300)}",
        ) from exc
    return removed


def summarise_problems(result: ObjectRestoreResult) -> str:
    return "; ".join(result.problems[:20])


def raise_if_unrecoverable(result: ObjectRestoreResult, expected_count: int) -> None:
    """Turn per-object problems into a single verdict about the backup."""
    if result.problems:
        raise VerificationFailure(
            FAILURE_OBJECT_RESTORE_FAILED,
            f"{len(result.problems)} of {expected_count} backed-up objects could not be "
            f"restored intact: {summarise_problems(result)}",
        )
