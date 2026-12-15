"""Read-only access to the backup repository.

The client built here uses an identity scoped to Read+List on the backup
bucket. Every write-shaped boto3 call is absent by construction: this module
exposes only ``get``, ``head`` and ``list`` operations, so no code path in
the verifier can modify or delete a completed backup package even by
mistake.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Iterator

import boto3
from botocore.client import Config
from botocore.exceptions import BotoCoreError, ClientError

from app.config import get_settings


class RepositoryError(RuntimeError):
    """The backup repository could not be reached or read."""


class ArtifactMissingError(RepositoryError):
    """A specific object is absent from the repository."""


@dataclass(frozen=True)
class ObjectSummary:
    key: str
    size_bytes: int


def build_repository_client():
    s = get_settings()
    return boto3.client(
        "s3",
        endpoint_url=s.backup_s3_endpoint_url,
        region_name=s.backup_s3_region,
        aws_access_key_id=s.verifier_s3_access_key,
        aws_secret_access_key=s.verifier_s3_secret_key,
        config=Config(
            signature_version="s3v4",
            s3={"addressing_style": "path"},
            retries={"max_attempts": 3, "mode": "standard"},
        ),
    )


def _missing(error: ClientError) -> bool:
    code = error.response.get("Error", {}).get("Code", "")
    status = error.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
    return code in ("404", "NoSuchKey", "NotFound") or status == 404


def head_object(client, bucket: str, key: str) -> ObjectSummary:
    try:
        response = client.head_object(Bucket=bucket, Key=key)
    except ClientError as exc:
        if _missing(exc):
            raise ArtifactMissingError(f"backup artifact '{key}' is not present") from exc
        raise RepositoryError(f"could not read backup artifact '{key}'") from exc
    except BotoCoreError as exc:
        raise RepositoryError(f"could not read backup artifact '{key}'") from exc
    return ObjectSummary(key=key, size_bytes=int(response.get("ContentLength", 0)))


def get_json(client, bucket: str, key: str) -> dict[str, Any]:
    try:
        response = client.get_object(Bucket=bucket, Key=key)
        raw = response["Body"].read()
    except ClientError as exc:
        if _missing(exc):
            raise ArtifactMissingError(f"backup artifact '{key}' is not present") from exc
        raise RepositoryError(f"could not read backup artifact '{key}'") from exc
    except BotoCoreError as exc:
        raise RepositoryError(f"could not read backup artifact '{key}'") from exc
    try:
        document = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RepositoryError(f"backup artifact '{key}' is not valid JSON") from exc
    if not isinstance(document, dict):
        raise RepositoryError(f"backup artifact '{key}' is not a JSON object")
    return document


def download_to_file(client, bucket: str, key: str, destination, chunk_bytes: int) -> int:
    """Stream an object to an open binary file handle. Returns bytes written.

    Streaming matters: a database archive can be far larger than available
    memory, and buffering it would turn a verification into an outage of the
    verifier itself.
    """
    try:
        response = client.get_object(Bucket=bucket, Key=key)
        body = response["Body"]
        written = 0
        while True:
            chunk = body.read(chunk_bytes)
            if not chunk:
                break
            destination.write(chunk)
            written += len(chunk)
        return written
    except ClientError as exc:
        if _missing(exc):
            raise ArtifactMissingError(f"backup artifact '{key}' is not present") from exc
        raise RepositoryError(f"could not download backup artifact '{key}'") from exc
    except BotoCoreError as exc:
        raise RepositoryError(f"could not download backup artifact '{key}'") from exc


def iter_object_stream(client, bucket: str, key: str, chunk_bytes: int) -> Iterator[bytes]:
    """Yield an object's bytes in chunks."""
    try:
        response = client.get_object(Bucket=bucket, Key=key)
        body = response["Body"]
    except ClientError as exc:
        if _missing(exc):
            raise ArtifactMissingError(f"backup artifact '{key}' is not present") from exc
        raise RepositoryError(f"could not download backup artifact '{key}'") from exc
    except BotoCoreError as exc:
        raise RepositoryError(f"could not download backup artifact '{key}'") from exc

    while True:
        chunk = body.read(chunk_bytes)
        if not chunk:
            break
        yield chunk


def list_package_objects(client, bucket: str, prefix: str) -> list[ObjectSummary]:
    """List everything stored under one backup package prefix."""
    normalised = prefix if prefix.endswith("/") else prefix + "/"
    results: list[ObjectSummary] = []
    try:
        paginator = client.get_paginator("list_objects_v2")
        for page in paginator.paginate(Bucket=bucket, Prefix=normalised):
            for item in page.get("Contents", []) or []:
                results.append(
                    ObjectSummary(key=item["Key"], size_bytes=int(item.get("Size", 0)))
                )
    except (ClientError, BotoCoreError) as exc:
        raise RepositoryError("could not list the backup package") from exc
    return results
