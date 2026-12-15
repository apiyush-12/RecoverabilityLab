"""Idempotent object-storage initialisation.

Waits for the S3-compatible endpoint to accept authenticated requests, then
creates the buckets the lab needs if they are absent:

* the demo application's source bucket
* the RecoverabilityLab backup repository, kept deliberately separate
* the research workload bucket, but only when RESEARCH_S3_BUCKET is set.
  The research identity is scoped to that one bucket and cannot create it,
  so the admin initialiser does it here instead

Running this repeatedly is safe and makes no destructive change.
"""
from __future__ import annotations

import os
import sys
import time

import boto3
from botocore.client import Config
from botocore.exceptions import BotoCoreError, ClientError

ENDPOINT = os.environ["S3_ENDPOINT_URL"]
ACCESS_KEY = os.environ["S3_ACCESS_KEY"]
SECRET_KEY = os.environ["S3_SECRET_KEY"]
REGION = os.environ.get("S3_REGION", "us-east-1")
TIMEOUT_SECONDS = int(os.environ.get("STORAGE_INIT_TIMEOUT", "120"))

REQUIRED_BUCKETS = [
    bucket
    for bucket in (
        os.environ.get("DEMO_S3_BUCKET", "company-invoices"),
        os.environ.get("BACKUP_S3_BUCKET", "recoverability-backups"),
        # Empty unless research mode is configured, in which case the
        # bucket is created here rather than by the scoped research identity.
        os.environ.get("RESEARCH_S3_BUCKET", ""),
    )
    if bucket
]


def build_client():
    return boto3.client(
        "s3",
        endpoint_url=ENDPOINT,
        aws_access_key_id=ACCESS_KEY,
        aws_secret_access_key=SECRET_KEY,
        region_name=REGION,
        config=Config(
            signature_version="s3v4",
            s3={"addressing_style": "path"},
            retries={"max_attempts": 1, "mode": "standard"},
            connect_timeout=3,
            read_timeout=5,
        ),
    )


def main() -> int:
    deadline = time.time() + TIMEOUT_SECONDS
    client = build_client()

    while time.time() < deadline:
        try:
            client.list_buckets()
            break
        except (ClientError, BotoCoreError) as exc:
            print(f"Waiting for object storage at {ENDPOINT}: {type(exc).__name__}", flush=True)
            time.sleep(2)
    else:
        print(f"ERROR: object storage did not become ready within {TIMEOUT_SECONDS}s", flush=True)
        return 1

    existing = {bucket["Name"] for bucket in client.list_buckets().get("Buckets", [])}

    for bucket in REQUIRED_BUCKETS:
        if bucket in existing:
            print(f"Bucket '{bucket}' already exists; nothing to do.", flush=True)
            continue
        try:
            client.create_bucket(Bucket=bucket)
            print(f"Created bucket '{bucket}'.", flush=True)
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code")
            if code in ("BucketAlreadyOwnedByYou", "BucketAlreadyExists"):
                print(f"Bucket '{bucket}' already exists; nothing to do.", flush=True)
                continue
            print(f"ERROR: could not create bucket '{bucket}': {code}", flush=True)
            return 1

    print(f"Object storage ready. Buckets: {sorted(REQUIRED_BUCKETS)}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
