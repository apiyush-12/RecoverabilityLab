"""Manifest generation and validation."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app.services.manifest import (
    ManifestValidationError,
    build_checksums,
    build_manifest,
    utc_iso,
    validate_manifest,
)
from app.services.object_backup import BackedUpObject
from app.services.pg_backup import DatabaseArchive

STARTED = datetime(2026, 12, 12, 9, 0, 0, tzinfo=timezone.utc)
COMPLETED = STARTED + timedelta(seconds=30)

ARCHIVE = DatabaseArchive(
    path=Path("database.dump"),
    size_bytes=245760,
    sha256="a" * 64,
    server_version="16.6",
)

OBJECTS = [
    BackedUpObject(
        source_key="invoices/INV-001.pdf",
        backup_key="applications/APP-001/BK-001/objects/invoices/INV-001.pdf",
        size_bytes=20480,
        content_type="application/pdf",
        sha256="b" * 64,
    ),
    BackedUpObject(
        source_key="reports/2026/q4.bin",
        backup_key="applications/APP-001/BK-001/objects/reports/2026/q4.bin",
        size_bytes=512,
        content_type="application/octet-stream",
        sha256="c" * 64,
    ),
]


def make_manifest(**overrides):
    kwargs = dict(
        backup_id="BK-001",
        application_id="APP-001",
        application_name="Invoice Management",
        backup_type="FULL",
        trigger_type="MANUAL",
        consistency_mode="COORDINATED_WRITE_PAUSE",
        backup_method="pg_dump_custom_format",
        started_at=STARTED,
        completed_at=COMPLETED,
        repository_bucket="recoverability-backups",
        repository_prefix="applications/APP-001/BK-001",
        database_type="postgresql",
        database_archive=ARCHIVE,
        objects=OBJECTS,
        warnings=[],
        application_criticality="high",
        application_schema_version="tables:3:abc123",
    )
    kwargs.update(overrides)
    return build_manifest(**kwargs)


def test_manifest_reports_real_captured_values() -> None:
    manifest = make_manifest()
    assert manifest["manifest_version"] == 1
    assert manifest["backup_id"] == "BK-001"
    assert manifest["database"]["sha256"] == "a" * 64
    assert manifest["database"]["size_bytes"] == 245760
    assert manifest["statistics"]["file_count"] == 2
    assert manifest["statistics"]["object_storage_size_bytes"] == 20480 + 512
    assert manifest["statistics"]["total_size_bytes"] == 245760 + 20480 + 512
    assert manifest["duration_seconds"] == 30.0


def test_manifest_timestamps_are_utc_with_a_z_suffix() -> None:
    manifest = make_manifest()
    assert manifest["started_at"] == "2026-12-12T09:00:00Z"
    assert manifest["completed_at"] == "2026-12-12T09:00:30Z"


def test_utc_iso_converts_other_timezones() -> None:
    local = datetime(2026, 12, 12, 11, 0, 0, tzinfo=timezone(timedelta(hours=2)))
    assert utc_iso(local) == "2026-12-12T09:00:00Z"


def test_manifest_object_entries_are_package_relative() -> None:
    manifest = make_manifest()
    keys = [entry["backup_key"] for entry in manifest["objects"]]
    assert keys == ["objects/invoices/INV-001.pdf", "objects/reports/2026/q4.bin"]
    assert [entry["source_key"] for entry in manifest["objects"]] == [
        "invoices/INV-001.pdf",
        "reports/2026/q4.bin",
    ]


def test_manifest_never_claims_a_backup_is_verified() -> None:
    assert make_manifest()["verification_status"] == "UNTESTED"


def test_valid_manifest_passes_validation() -> None:
    validate_manifest(make_manifest())


def test_manifest_with_warnings_counts_them() -> None:
    manifest = make_manifest(warnings=["object changed size during capture"])
    assert manifest["statistics"]["warning_count"] == 1
    validate_manifest(manifest)


@pytest.mark.parametrize(
    "missing_key",
    ["backup_id", "application_id", "database", "objects", "statistics", "consistency_mode"],
)
def test_missing_required_key_is_rejected(missing_key) -> None:
    manifest = make_manifest()
    del manifest[missing_key]
    with pytest.raises(ManifestValidationError, match="missing required keys"):
        validate_manifest(manifest)


def test_unsupported_manifest_version_is_rejected() -> None:
    manifest = make_manifest()
    manifest["manifest_version"] = 99
    with pytest.raises(ManifestValidationError, match="unsupported manifest_version"):
        validate_manifest(manifest)


def test_non_utc_timestamp_is_rejected() -> None:
    manifest = make_manifest()
    manifest["completed_at"] = "2026-12-12T09:00:30+02:00"
    with pytest.raises(ManifestValidationError, match="UTC timestamp"):
        validate_manifest(manifest)


def test_invalid_database_digest_is_rejected() -> None:
    manifest = make_manifest()
    manifest["database"]["sha256"] = "not-a-digest"
    with pytest.raises(ManifestValidationError, match="64-character hex"):
        validate_manifest(manifest)


def test_an_etag_shaped_digest_is_rejected() -> None:
    """A 32-character MD5-style ETag must not pass as a SHA-256."""
    manifest = make_manifest()
    manifest["objects"][0]["sha256"] = "d41d8cd98f00b204e9800998ecf8427e"
    with pytest.raises(ManifestValidationError, match="invalid sha256"):
        validate_manifest(manifest)


def test_zero_size_database_archive_is_rejected() -> None:
    manifest = make_manifest()
    manifest["database"]["size_bytes"] = 0
    with pytest.raises(ManifestValidationError, match="positive integer"):
        validate_manifest(manifest)


def test_file_count_mismatch_is_rejected() -> None:
    manifest = make_manifest()
    manifest["statistics"]["file_count"] = 99
    with pytest.raises(ManifestValidationError, match="file_count"):
        validate_manifest(manifest)


def test_object_entry_missing_a_field_is_rejected() -> None:
    manifest = make_manifest()
    del manifest["objects"][0]["size_bytes"]
    with pytest.raises(ManifestValidationError, match="missing 'size_bytes'"):
        validate_manifest(manifest)


@pytest.mark.parametrize(
    "field", ["password", "secret_key", "access_key", "db_credential", "auth_token"]
)
def test_credential_like_fields_are_rejected(field) -> None:
    manifest = make_manifest()
    manifest["database"][field] = "hunter2"
    with pytest.raises(ManifestValidationError, match="credential-like field"):
        validate_manifest(manifest)


def test_generated_manifest_contains_no_credentials() -> None:
    import json

    text = json.dumps(make_manifest()).lower()
    for forbidden in ("password", "secret", "access_key", "hunter2"):
        assert forbidden not in text


def test_checksums_document_lists_every_artifact() -> None:
    checksums = build_checksums(database_archive=ARCHIVE, objects=OBJECTS)
    assert checksums["algorithm"] == "sha256"
    assert checksums["database"]["sha256"] == "a" * 64
    assert set(checksums["objects"]) == {"invoices/INV-001.pdf", "reports/2026/q4.bin"}
    assert checksums["objects"]["invoices/INV-001.pdf"]["size_bytes"] == 20480


def test_empty_object_set_produces_a_valid_manifest() -> None:
    manifest = make_manifest(objects=[])
    validate_manifest(manifest)
    assert manifest["statistics"]["file_count"] == 0
    assert manifest["statistics"]["object_storage_size_bytes"] == 0
