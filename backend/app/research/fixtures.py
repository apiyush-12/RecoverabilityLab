"""Disposable research fixtures built from real backup packages.

Three of the eight scenarios inject a fault into the *package* rather than
into the application state. They cannot be produced by capturing a backup,
because the backup engine would faithfully record whatever it found. So they
are built here, by copying a real package into a new, clearly marked
research namespace and then damaging the copy.

Two rules make that safe, and both are enforced rather than documented:

* **Never mutate a source package.** Every write goes to a generated prefix
  under ``research/``, and a prefix that already holds anything is refused.
  The source is only ever read.
* **Never let a fixture look like a recovery point.** Fixture backups carry
  the ``BK-RSC-`` id prefix, which is what cleanup matches on and what keeps
  them distinguishable in the inventory.

This runs in the control plane because the control plane already holds the
backup repository credentials. The research runner deliberately does not,
which is why it asks for a fixture over HTTP instead of building one.

The archives here are **real** ``pg_dump`` archives, taken from real
captures. That is the point: an application-level research label drawn from
a placeholder archive would be measuring the placeholder.
"""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from botocore.exceptions import BotoCoreError, ClientError
from rlab_shared.checksums import sha256_of_bytes
from rlab_shared.manifest_schema import (
    CHECKSUMS_NAME,
    DATABASE_ARCHIVE_NAME,
    MANIFEST_NAME,
    ManifestValidationError,
    assert_within_prefix,
    validate_manifest,
)

from app.config import get_backup_repository
from app.models import Application, Backup
from app.models.enums import (
    BACKUP_COMPLETED,
    FAULT_SEVERITY_HIGH,
    FAULT_SEVERITY_LOW,
    FAULT_SEVERITY_MEDIUM,
    READINESS_UNTESTED,
    RESEARCH_BACKUP_ID_PREFIX,
    RESEARCH_REPOSITORY_ROOT,
)
from app.services import repository as repository_service

logger = logging.getLogger("control_plane.research.fixtures")

# Where every research fixture lives. Nothing outside this prefix is written.
FIXTURE_ROOT = f"{RESEARCH_REPOSITORY_ROOT}/fixtures"
# Fixtures that exist to trigger a recovery-environment error. The
# verification worker treats this prefix specially, and only when its
# research fault setting is explicitly turned on.
FAULT_ROOT = f"{RESEARCH_REPOSITORY_ROOT}/faults"

SAFE_SEGMENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")

# A fixture is a copy, so it costs real storage. Refusing an oversized source
# keeps a research run from filling the repository by accident.
MAX_FIXTURE_BYTES = 512 * 1024 * 1024
MAX_SINGLE_OBJECT_BYTES = 64 * 1024 * 1024

# How much of an artifact a corruption severity rewrites. Even HIGH leaves
# the file the same length, because a length change would be caught by a
# cheaper check than the one this scenario is meant to exercise.
CORRUPTION_BYTES = {
    FAULT_SEVERITY_LOW: 1,
    FAULT_SEVERITY_MEDIUM: 64,
    FAULT_SEVERITY_HIGH: 4096,
}


class FixtureError(RuntimeError):
    """Raised when a research fixture cannot be built."""


@dataclass
class BuiltFixture:
    backup_id: str
    prefix: str
    manifest: dict[str, Any]
    objects_written: int
    bytes_written: int
    description: str


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _assert_research_prefix(prefix: str) -> None:
    """Nothing in this module may write outside the research namespace."""
    if not (
        prefix.startswith(f"{FIXTURE_ROOT}/") or prefix.startswith(f"{FAULT_ROOT}/")
    ):
        raise FixtureError(
            f"refusing to write to '{prefix}': research fixtures live only under "
            f"'{FIXTURE_ROOT}/' and '{FAULT_ROOT}/'"
        )


def fixture_prefix(scenario_id: str, *, fault_environment: bool = False) -> str:
    if not SAFE_SEGMENT.match(scenario_id):
        raise FixtureError(f"unsafe scenario identifier {scenario_id!r}")
    stamp = _utcnow().strftime("%Y%m%dT%H%M%SZ")
    root = FAULT_ROOT if fault_environment else FIXTURE_ROOT
    return f"{root}/{scenario_id}/{stamp}"


def fixture_backup_id(scenario_id: str, label: str) -> str:
    if not SAFE_SEGMENT.match(scenario_id) or not SAFE_SEGMENT.match(label):
        raise FixtureError("unsafe fixture identifier")
    return f"{RESEARCH_BACKUP_ID_PREFIX}{label}-{scenario_id}"


# ---------------------------------------------------------------------------
# Reading a source package
# ---------------------------------------------------------------------------


@dataclass
class SourcePackage:
    backup: Backup
    prefix: str
    manifest: dict[str, Any]
    checksums: dict[str, Any]


def load_source(backup: Backup) -> SourcePackage:
    """Read a completed package's manifest and checksums. Read-only."""
    if backup.status != BACKUP_COMPLETED:
        raise FixtureError(
            f"backup '{backup.backup_id}' is {backup.status}; a fixture can only be "
            "derived from a completed package"
        )
    prefix = backup.repository_prefix.rstrip("/")
    try:
        manifest = repository_service.get_json(f"{prefix}/{MANIFEST_NAME}")
        checksums = repository_service.get_json(f"{prefix}/{CHECKSUMS_NAME}")
    except FileNotFoundError as exc:
        raise FixtureError(
            f"source package '{prefix}' is missing {exc}; it cannot be copied"
        ) from exc
    try:
        validate_manifest(manifest)
    except ManifestValidationError as exc:
        raise FixtureError(f"source manifest is not valid: {exc}") from exc

    total = manifest.get("statistics", {}).get("total_size_bytes") or 0
    if total > MAX_FIXTURE_BYTES:
        raise FixtureError(
            f"source package is {total} bytes, above the {MAX_FIXTURE_BYTES} byte "
            "fixture limit; copying it would consume too much repository storage"
        )
    return SourcePackage(backup=backup, prefix=prefix, manifest=manifest, checksums=checksums)


def _read_object(prefix: str, relative: str) -> bytes:
    key = f"{prefix}/{relative}"
    assert_within_prefix(key, prefix)
    client = repository_service.get_repository_client()
    try:
        head = client.head_object(Bucket=repository_service.repository_bucket(), Key=key)
    except (ClientError, BotoCoreError) as exc:
        raise FixtureError(f"cannot read '{relative}' from the source package") from exc
    size = head.get("ContentLength") or 0
    if size > MAX_SINGLE_OBJECT_BYTES:
        raise FixtureError(
            f"'{relative}' is {size} bytes, above the per-object fixture limit"
        )
    try:
        response = client.get_object(
            Bucket=repository_service.repository_bucket(), Key=key
        )
        return response["Body"].read()
    except (ClientError, BotoCoreError) as exc:
        raise FixtureError(f"cannot read '{relative}' from the source package") from exc


def _assert_prefix_unused(prefix: str) -> None:
    _assert_research_prefix(prefix)
    client = repository_service.get_repository_client()
    try:
        response = client.list_objects_v2(
            Bucket=repository_service.repository_bucket(), Prefix=f"{prefix}/", MaxKeys=1
        )
    except (ClientError, BotoCoreError) as exc:
        raise FixtureError("cannot inspect the research fixture namespace") from exc
    if response.get("KeyCount", 0) > 0:
        raise FixtureError(f"'{prefix}/' already contains objects; refusing to overwrite")


def _write(prefix: str, relative: str, body: bytes, content_type: str) -> None:
    _assert_research_prefix(prefix)
    client = repository_service.get_repository_client()
    try:
        client.put_object(
            Bucket=repository_service.repository_bucket(),
            Key=f"{prefix}/{relative}",
            Body=body,
            ContentType=content_type,
        )
    except (ClientError, BotoCoreError) as exc:
        raise FixtureError(f"cannot write '{relative}' into the research fixture") from exc


def _finalise_package(
    prefix: str, manifest: dict[str, Any], checksums: dict[str, Any]
) -> None:
    """Write checksums then the manifest, in that order.

    Manifest-last matches the Phase 2 writer exactly: the manifest's presence
    is what marks a package complete, so a fixture must not advertise itself
    before its bytes are in place.
    """
    validate_manifest(manifest)
    _write(prefix, CHECKSUMS_NAME, json.dumps(checksums, indent=2).encode("utf-8"), "application/json")
    _write(prefix, MANIFEST_NAME, json.dumps(manifest, indent=2).encode("utf-8"), "application/json")


def _retarget(manifest: dict[str, Any], *, backup_id: str, prefix: str, note: str) -> dict[str, Any]:
    document = json.loads(json.dumps(manifest))
    document["backup_id"] = backup_id
    document["repository"] = {
        "bucket": get_backup_repository().default_bucket,
        "prefix": prefix,
    }
    document["notes"] = note
    document["verification_status"] = "UNTESTED"
    return document


# ---------------------------------------------------------------------------
# Scenario C: corrupted backup artifact
# ---------------------------------------------------------------------------


def corrupt_bytes(body: bytes, *, severity: str, seed: int) -> bytes:
    """Flip a run of bytes in place, leaving the length unchanged.

    Length-preserving on purpose. A truncated file is caught by a size
    comparison that costs nothing; silent in-place corruption is only caught
    by recomputing the hash from storage, which is the check this scenario
    exists to exercise.
    """
    count = CORRUPTION_BYTES.get(severity, CORRUPTION_BYTES[FAULT_SEVERITY_MEDIUM])
    if len(body) <= count + 16:
        raise FixtureError("artifact is too small to corrupt meaningfully")
    # Deterministic offset, so the same seed produces the same corruption.
    # Kept away from the first bytes so the file still looks like its format
    # and the damage is not detectable from the magic number alone.
    start = 16 + (seed % (len(body) - count - 16))
    damaged = bytearray(body)
    for index in range(start, start + count):
        damaged[index] ^= 0xFF
    return bytes(damaged)


def build_corrupted_fixture(
    session,
    *,
    scenario_id: str,
    source: SourcePackage,
    application: Application,
    severity: str = FAULT_SEVERITY_HIGH,
    seed: int = 0,
) -> BuiltFixture:
    """Copy a real package and silently corrupt its database archive.

    Every recorded digest is left exactly as the source wrote it, so the
    manifest still claims the archive is intact. Nothing short of hashing
    the stored bytes will notice.
    """
    prefix = fixture_prefix(scenario_id)
    _assert_prefix_unused(prefix)

    archive = _read_object(source.prefix, DATABASE_ARCHIVE_NAME)
    damaged = corrupt_bytes(archive, severity=severity, seed=seed)
    if damaged == archive:  # pragma: no cover - xor always changes the bytes
        raise FixtureError("corruption produced identical bytes")
    _write(prefix, DATABASE_ARCHIVE_NAME, damaged, "application/octet-stream")

    written = len(damaged)
    count = 0
    for entry in source.manifest.get("objects", []):
        body = _read_object(source.prefix, entry["backup_key"])
        _write(prefix, entry["backup_key"], body, entry.get("content_type", "application/pdf"))
        written += len(body)
        count += 1

    backup_id = fixture_backup_id(scenario_id, "C")
    manifest = _retarget(
        source.manifest,
        backup_id=backup_id,
        prefix=prefix,
        note=(
            "Research fixture derived from a real backup package. The database "
            "archive bytes were altered in place while every recorded checksum "
            "was left untouched, reproducing silent storage corruption."
        ),
    )
    _finalise_package(prefix, manifest, source.checksums)

    record = register_fixture_backup(
        session,
        backup_id=backup_id,
        application=application,
        prefix=prefix,
        manifest=manifest,
        source_backup=source.backup,
    )
    logger.info(
        "Research fixture built",
        extra={
            "context": {
                "scenario_id": scenario_id,
                "fixture_backup_id": record.backup_id,
                "kind": "CORRUPTED_BACKUP_ARTIFACT",
                "severity": severity,
            }
        },
    )
    return BuiltFixture(
        backup_id=backup_id,
        prefix=prefix,
        manifest=manifest,
        objects_written=count,
        bytes_written=written,
        description=(
            f"database archive corrupted at severity {severity}; all recorded "
            "checksums preserved"
        ),
    )


# ---------------------------------------------------------------------------
# Scenario D: temporal mismatch
# ---------------------------------------------------------------------------


def build_temporal_fixture(
    session,
    *,
    scenario_id: str,
    newer: SourcePackage,
    older: SourcePackage,
    application: Application,
) -> BuiltFixture:
    """Combine a later database state with an earlier set of objects.

    Both halves are genuine and every checksum is recomputed to match the
    bytes actually included, so integrity validation passes cleanly. The
    database simply refers to invoices whose documents belong to an earlier
    point in time and were never captured alongside it.

    This is the failure mode a per-service backup schedule produces in
    practice, and it is invisible to any check that looks at one service at
    a time.
    """
    newer_objects = {entry["source_key"] for entry in newer.manifest.get("objects", [])}
    older_objects = {entry["source_key"] for entry in older.manifest.get("objects", [])}
    if not newer_objects - older_objects:
        raise FixtureError(
            "the two captures reference the same objects, so recombining them "
            "would not produce an inconsistency; generate more workload between "
            "the captures"
        )

    prefix = fixture_prefix(scenario_id)
    _assert_prefix_unused(prefix)

    archive = _read_object(newer.prefix, DATABASE_ARCHIVE_NAME)
    _write(prefix, DATABASE_ARCHIVE_NAME, archive, "application/octet-stream")
    written = len(archive)

    entries: list[dict[str, Any]] = []
    checksum_objects: dict[str, dict[str, Any]] = {}
    count = 0
    for entry in older.manifest.get("objects", []):
        body = _read_object(older.prefix, entry["backup_key"])
        digest = sha256_of_bytes(body)
        _write(prefix, entry["backup_key"], body, entry.get("content_type", "application/pdf"))
        # Recomputed from the bytes written here, not copied from the source
        # manifest: the fixture's checksums must be true of the fixture.
        entries.append({**entry, "sha256": digest, "size_bytes": len(body)})
        checksum_objects[entry["source_key"]] = {"sha256": digest, "size_bytes": len(body)}
        written += len(body)
        count += 1

    backup_id = fixture_backup_id(scenario_id, "D")
    manifest = _retarget(
        newer.manifest,
        backup_id=backup_id,
        prefix=prefix,
        note=(
            "Research fixture combining a later database state with an earlier "
            "object-storage state. Every checksum is correct for the bytes "
            "included; the inconsistency is between the two services."
        ),
    )
    manifest["objects"] = entries
    object_bytes = sum(entry["size_bytes"] for entry in entries)
    archive_digest = sha256_of_bytes(archive)
    manifest["database"] = {
        **newer.manifest["database"],
        "sha256": archive_digest,
        "size_bytes": len(archive),
    }
    manifest["statistics"] = {
        "file_count": len(entries),
        "object_storage_size_bytes": object_bytes,
        "database_size_bytes": len(archive),
        "total_size_bytes": object_bytes + len(archive),
        "warning_count": 0,
    }
    checksums = {
        "algorithm": "sha256",
        "database": {
            "path": DATABASE_ARCHIVE_NAME,
            "sha256": archive_digest,
            "size_bytes": len(archive),
        },
        "objects": checksum_objects,
    }
    _finalise_package(prefix, manifest, checksums)

    register_fixture_backup(
        session,
        backup_id=backup_id,
        application=application,
        prefix=prefix,
        manifest=manifest,
        source_backup=newer.backup,
    )
    missing = sorted(newer_objects - older_objects)
    logger.info(
        "Research fixture built",
        extra={
            "context": {
                "scenario_id": scenario_id,
                "fixture_backup_id": backup_id,
                "kind": "TEMPORAL_MISMATCH",
                "unmatched_objects": len(missing),
            }
        },
    )
    return BuiltFixture(
        backup_id=backup_id,
        prefix=prefix,
        manifest=manifest,
        objects_written=count,
        bytes_written=written,
        description=(
            f"database from {newer.backup.backup_id} combined with objects from "
            f"{older.backup.backup_id}; {len(missing)} referenced object(s) absent"
        ),
    )


# ---------------------------------------------------------------------------
# Scenario G: induced recovery-environment error
# ---------------------------------------------------------------------------


def build_environment_fault_fixture(
    session,
    *,
    scenario_id: str,
    source: SourcePackage,
    application: Application,
) -> BuiltFixture:
    """An exact, undamaged copy placed under the research fault prefix.

    The package is sound. The verification worker fails on it anyway, but
    only when its ``VERIFIER_RESEARCH_FAULT_PREFIX`` setting is explicitly
    configured -- it is empty by default, so no normal deployment can take
    this path.

    This is how the dataset gets a genuine ERROR without stopping a
    container: the run really does fail in the lab, the control plane really
    does record INCONCLUSIVE rather than VERIFICATION_FAILED, and the
    labelling rules really do exclude it. A simulated outcome would prove
    none of those things.
    """
    prefix = fixture_prefix(scenario_id, fault_environment=True)
    _assert_prefix_unused(prefix)

    archive = _read_object(source.prefix, DATABASE_ARCHIVE_NAME)
    _write(prefix, DATABASE_ARCHIVE_NAME, archive, "application/octet-stream")
    written = len(archive)
    count = 0
    for entry in source.manifest.get("objects", []):
        body = _read_object(source.prefix, entry["backup_key"])
        _write(prefix, entry["backup_key"], body, entry.get("content_type", "application/pdf"))
        written += len(body)
        count += 1

    backup_id = fixture_backup_id(scenario_id, "G")
    manifest = _retarget(
        source.manifest,
        backup_id=backup_id,
        prefix=prefix,
        note=(
            "Research fixture: an undamaged copy of a real package, placed where "
            "the verification worker's research fault setting induces a recovery "
            "environment failure. The backup itself is sound."
        ),
    )
    _finalise_package(prefix, manifest, source.checksums)
    register_fixture_backup(
        session,
        backup_id=backup_id,
        application=application,
        prefix=prefix,
        manifest=manifest,
        source_backup=source.backup,
    )
    return BuiltFixture(
        backup_id=backup_id,
        prefix=prefix,
        manifest=manifest,
        objects_written=count,
        bytes_written=written,
        description=(
            "undamaged copy under the research fault prefix; the lab is expected "
            "to error, and the backup must not be labelled as failed"
        ),
    )


# ---------------------------------------------------------------------------
# Control plane record
# ---------------------------------------------------------------------------


def register_fixture_backup(
    session,
    *,
    backup_id: str,
    application: Application,
    prefix: str,
    manifest: dict[str, Any],
    source_backup: Backup,
) -> Backup:
    """Record a fixture as a COMPLETED backup, marked as a fixture.

    The ``BK-RSC-`` prefix is what keeps a fixture distinguishable from a
    real recovery point, and it is what cleanup matches on.
    """
    if not backup_id.startswith(RESEARCH_BACKUP_ID_PREFIX):
        raise FixtureError(
            f"research fixture ids must start with {RESEARCH_BACKUP_ID_PREFIX}"
        )
    _assert_research_prefix(prefix)

    statistics = manifest["statistics"]
    bucket = get_backup_repository().default_bucket
    now = _utcnow()
    backup = Backup(
        backup_id=backup_id,
        application_id=application.application_id,
        backup_type="FULL",
        trigger_type="MANUAL",
        status=BACKUP_COMPLETED,
        verification_status=READINESS_UNTESTED,
        consistency_mode=source_backup.consistency_mode,
        backup_method=source_backup.backup_method,
        repository_bucket=bucket,
        repository_prefix=prefix,
        manifest_location=f"{prefix}/{MANIFEST_NAME}",
        database_size_bytes=manifest["database"]["size_bytes"],
        database_sha256=manifest["database"]["sha256"],
        object_storage_size_bytes=statistics["object_storage_size_bytes"],
        total_size_bytes=statistics["total_size_bytes"],
        file_count=statistics["file_count"],
        # Not inflated to mark the fixture as faulty. A faulty backup that
        # looks ordinary in its metadata is exactly what the dataset needs.
        warning_count=source_backup.warning_count,
        database_type=source_backup.database_type,
        application_criticality=application.criticality,
        application_schema_version=source_backup.application_schema_version,
        database_server_version=source_backup.database_server_version,
        started_at=now,
        completed_at=now,
        duration_seconds=source_backup.duration_seconds,
    )
    session.add(backup)
    session.commit()
    session.refresh(backup)
    return backup


# ---------------------------------------------------------------------------
# Cleanup
# ---------------------------------------------------------------------------


def delete_fixture_objects(prefix: str) -> int:
    """Delete one fixture's objects. Scoped to the research namespace."""
    _assert_research_prefix(prefix)
    client = repository_service.get_repository_client()
    bucket = repository_service.repository_bucket()
    removed = 0
    paginator = client.get_paginator("list_objects_v2")
    for page in paginator.paginate(Bucket=bucket, Prefix=f"{prefix.rstrip('/')}/"):
        batch = [{"Key": item["Key"]} for item in page.get("Contents", []) or []]
        if not batch:
            continue
        client.delete_objects(Bucket=bucket, Delete={"Objects": batch})
        removed += len(batch)
    return removed


__all__ = [
    "CORRUPTION_BYTES",
    "FAULT_ROOT",
    "FIXTURE_ROOT",
    "MAX_FIXTURE_BYTES",
    "BuiltFixture",
    "FixtureError",
    "SourcePackage",
    "build_corrupted_fixture",
    "build_environment_fault_fixture",
    "build_temporal_fixture",
    "corrupt_bytes",
    "delete_fixture_objects",
    "fixture_backup_id",
    "fixture_prefix",
    "load_source",
    "register_fixture_backup",
]
