"""S3-compatible object storage access for the demo application."""
from __future__ import annotations

import logging
from functools import lru_cache

import boto3
from botocore.client import Config
from botocore.exceptions import BotoCoreError, ClientError

from app.config import get_settings

logger = logging.getLogger(__name__)


class StorageError(RuntimeError):
    """Raised when an object-storage operation fails."""


@lru_cache(maxsize=1)
def get_s3_client():
    settings = get_settings()
    return boto3.client(
        "s3",
        endpoint_url=settings.s3_endpoint_url,
        aws_access_key_id=settings.s3_access_key,
        aws_secret_access_key=settings.s3_secret_key,
        region_name=settings.s3_region,
        config=Config(
            signature_version="s3v4",
            s3={"addressing_style": "path"},
            retries={"max_attempts": 3, "mode": "standard"},
            connect_timeout=5,
            read_timeout=15,
        ),
    )


def ensure_bucket() -> None:
    """Create the invoice bucket when missing. Safe to call repeatedly."""
    settings = get_settings()
    client = get_s3_client()
    try:
        client.head_bucket(Bucket=settings.s3_bucket)
        return
    except ClientError as exc:
        status = exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
        if status not in (403, 404):
            raise StorageError(f"Unable to inspect bucket: {exc.response.get('Error', {}).get('Code')}") from exc
    try:
        client.create_bucket(Bucket=settings.s3_bucket)
        logger.info("Created object storage bucket", extra={"context": {"bucket": settings.s3_bucket}})
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code")
        if code not in ("BucketAlreadyOwnedByYou", "BucketAlreadyExists"):
            raise StorageError(f"Unable to create bucket: {code}") from exc


def put_object(key: str, body: bytes, content_type: str = "application/pdf") -> None:
    settings = get_settings()
    try:
        get_s3_client().put_object(
            Bucket=settings.s3_bucket, Key=key, Body=body, ContentType=content_type
        )
    except (ClientError, BotoCoreError) as exc:
        raise StorageError(f"Failed to store object '{key}'") from exc


def get_object(key: str) -> tuple[bytes, str]:
    settings = get_settings()
    try:
        response = get_s3_client().get_object(Bucket=settings.s3_bucket, Key=key)
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code")
        if code in ("NoSuchKey", "404", "NoSuchBucket"):
            raise FileNotFoundError(key) from exc
        raise StorageError(f"Failed to read object '{key}'") from exc
    except BotoCoreError as exc:
        raise StorageError(f"Failed to read object '{key}'") from exc
    return response["Body"].read(), response.get("ContentType", "application/pdf")


def object_exists(key: str) -> bool:
    settings = get_settings()
    try:
        get_s3_client().head_object(Bucket=settings.s3_bucket, Key=key)
        return True
    except ClientError:
        return False
    except BotoCoreError as exc:
        raise StorageError(f"Failed to probe object '{key}'") from exc


def delete_object(key: str) -> None:
    """Best-effort cleanup used to avoid orphaned objects on failed writes."""
    settings = get_settings()
    try:
        get_s3_client().delete_object(Bucket=settings.s3_bucket, Key=key)
    except (ClientError, BotoCoreError):
        logger.warning("Could not remove orphaned object", extra={"context": {"file_key": key}})
