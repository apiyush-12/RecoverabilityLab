"""Feature 3: package validation before any restore is attempted."""
from __future__ import annotations

import copy
import hashlib

import pytest

from app import integrity
from app.results import CheckRecorder, InfrastructureFailure, VerificationFailure
from tests.fakes import FakeS3

BUCKET = "recoverability-backups"
PREFIX = "APP-0001/BK-0001"


def _seed_package(store: FakeS3, manifest: dict, checksums: dict) -> tuple[bytes, bytes]:
    archive = b"PGDMP fake custom-format archive" * 32
    pdf = b"%PDF-1.4 fake invoice document" * 64
    manifest = copy.deepcopy(manifest)
    checksums = copy.deepcopy(checksums)

    archive_digest = hashlib.sha256(archive).hexdigest()
    pdf_digest = hashlib.sha256(pdf).hexdigest()

    manifest["database"]["sha256"] = archive_digest
    manifest["database"]["size_bytes"] = len(archive)
    manifest["objects"][0]["sha256"] = pdf_digest
    manifest["objects"][0]["size_bytes"] = len(pdf)
    manifest["statistics"]["database_size_bytes"] = len(archive)
    manifest["statistics"]["object_storage_size_bytes"] = len(pdf)

    checksums["database"]["sha256"] = archive_digest
    checksums["database"]["size_bytes"] = len(archive)
    checksums["objects"]["invoices/INV-001.pdf"] = {
        "sha256": pdf_digest,
        "size_bytes": len(pdf),
    }

    store.seed(BUCKET, f"{PREFIX}/database.dump", archive)
    store.seed(BUCKET, f"{PREFIX}/objects/invoices/INV-001.pdf", pdf, "application/pdf")
    store.seed_json(BUCKET, f"{PREFIX}/manifest.json", manifest)
    store.seed_json(BUCKET, f"{PREFIX}/checksums.json", checksums)
    return archive, pdf


def _load(store, **overrides):
    kwargs = {
        "client": store,
        "bucket": BUCKET,
        "prefix": PREFIX,
        "expected_backup_id": "BK-0001",
        "expected_application_id": "APP-0001",
        "recorded_database_sha256": None,
        "recorded_file_count": None,
        "recorder": CheckRecorder(),
    }
    kwargs.update(overrides)
    return integrity.load_and_validate(**kwargs), kwargs["recorder"]


def test_healthy_package_validates(sample_manifest, sample_checksums):
    store = FakeS3()
    archive, _ = _seed_package(store, sample_manifest, sample_checksums)
    package, recorder = _load(store)

    assert package.object_count == 1
    assert package.database_key == f"{PREFIX}/database.dump"
    assert package.objects["invoices/INV-001.pdf"]["backup_key"] == (
        f"{PREFIX}/objects/invoices/INV-001.pdf"
    )
    assert not recorder.has_failures()
    assert recorder.counts()["passed"] >= 5


def test_archive_digest_recomputed_from_stored_bytes(sample_manifest, sample_checksums):
    store = FakeS3()
    _seed_package(store, sample_manifest, sample_checksums)
    package, recorder = _load(store)
    integrity.verify_archive_digest(client=store, package=package, recorder=recorder)
    assert not recorder.has_failures()


def test_corrupted_archive_is_detected(sample_manifest, sample_checksums):
    """The digest must come from the bytes, not from any recorded field."""
    store = FakeS3()
    _seed_package(store, sample_manifest, sample_checksums)
    package, recorder = _load(store)

    # Silently corrupt the stored archive, leaving every record untouched.
    store.buckets[BUCKET][f"{PREFIX}/database.dump"]["body"] = b"corrupted bytes"

    with pytest.raises(VerificationFailure) as exc:
        integrity.verify_archive_digest(client=store, package=package, recorder=recorder)
    assert exc.value.category == "CHECKSUM_MISMATCH"
    assert recorder.has_failures()


def test_missing_manifest_is_a_finding_not_an_error(sample_manifest, sample_checksums):
    """A manifest is written last, so its absence means never completed."""
    store = FakeS3()
    _seed_package(store, sample_manifest, sample_checksums)
    del store.buckets[BUCKET][f"{PREFIX}/manifest.json"]

    with pytest.raises(VerificationFailure) as exc:
        _load(store)
    assert exc.value.category == "MISSING_ARTIFACT"


def test_unreadable_repository_is_an_error_not_a_finding(sample_manifest, sample_checksums):
    """A repository outage must never be reported against the backup."""
    store = FakeS3()
    _seed_package(store, sample_manifest, sample_checksums)
    store.fail_on.add(f"{PREFIX}/manifest.json")

    with pytest.raises(InfrastructureFailure) as exc:
        _load(store)
    assert exc.value.category == "INFRA_REPOSITORY_UNAVAILABLE"


def test_manifest_for_a_different_backup_is_rejected(sample_manifest, sample_checksums):
    store = FakeS3()
    _seed_package(store, sample_manifest, sample_checksums)
    with pytest.raises(VerificationFailure) as exc:
        _load(store, expected_backup_id="BK-0099")
    assert exc.value.category == "MANIFEST_INVALID"


@pytest.mark.parametrize(
    "bad_key",
    [
        "../../etc/passwd",
        "/absolute/path",
        "objects/../../escape.pdf",
        "C:/windows/system32/evil.dll",
        "objects/./nested.pdf",
    ],
)
def test_path_traversal_in_manifest_is_rejected(sample_manifest, sample_checksums, bad_key):
    """A manifest must not be able to direct reads outside its own package."""
    store = FakeS3()
    manifest = copy.deepcopy(sample_manifest)
    manifest["objects"][0]["backup_key"] = bad_key
    _seed_package(store, manifest, sample_checksums)
    # Re-seed the manifest, since _seed_package normalises digests.
    stored = store.buckets[BUCKET][f"{PREFIX}/manifest.json"]
    import json

    document = json.loads(stored["body"])
    document["objects"][0]["backup_key"] = bad_key
    store.seed_json(BUCKET, f"{PREFIX}/manifest.json", document)

    with pytest.raises(VerificationFailure) as exc:
        _load(store)
    assert exc.value.category in ("UNSAFE_MANIFEST_PATH", "MANIFEST_INVALID")


def test_checksums_disagreeing_with_manifest_is_a_finding(sample_manifest, sample_checksums):
    store = FakeS3()
    _seed_package(store, sample_manifest, sample_checksums)
    import json

    doc = json.loads(store.buckets[BUCKET][f"{PREFIX}/checksums.json"]["body"])
    doc["objects"]["invoices/INV-001.pdf"]["sha256"] = "c" * 64
    store.seed_json(BUCKET, f"{PREFIX}/checksums.json", doc)

    with pytest.raises(VerificationFailure) as exc:
        _load(store)
    assert exc.value.category == "CHECKSUM_MISMATCH"


def test_missing_object_artifact_is_detected(sample_manifest, sample_checksums):
    store = FakeS3()
    _seed_package(store, sample_manifest, sample_checksums)
    del store.buckets[BUCKET][f"{PREFIX}/objects/invoices/INV-001.pdf"]

    with pytest.raises(VerificationFailure) as exc:
        _load(store)
    assert exc.value.category == "MISSING_ARTIFACT"


def test_control_plane_metadata_mismatch_is_detected(sample_manifest, sample_checksums):
    """Two independent records of one event must agree."""
    store = FakeS3()
    _seed_package(store, sample_manifest, sample_checksums)
    with pytest.raises(VerificationFailure) as exc:
        _load(store, recorded_file_count=7)
    assert exc.value.category == "CHECKSUM_MISMATCH"


def test_control_plane_digest_mismatch_is_detected(sample_manifest, sample_checksums):
    store = FakeS3()
    _seed_package(store, sample_manifest, sample_checksums)
    with pytest.raises(VerificationFailure):
        _load(store, recorded_database_sha256="d" * 64)


def test_unsupported_manifest_version_is_rejected(sample_manifest, sample_checksums):
    store = FakeS3()
    _seed_package(store, sample_manifest, sample_checksums)
    import json

    doc = json.loads(store.buckets[BUCKET][f"{PREFIX}/manifest.json"]["body"])
    doc["manifest_version"] = 99
    store.seed_json(BUCKET, f"{PREFIX}/manifest.json", doc)

    with pytest.raises(VerificationFailure) as exc:
        _load(store)
    assert exc.value.category == "MANIFEST_INVALID"


def test_size_mismatch_between_manifest_and_stored_object(sample_manifest, sample_checksums):
    store = FakeS3()
    _seed_package(store, sample_manifest, sample_checksums)
    import json

    key = f"{PREFIX}/objects/invoices/INV-001.pdf"
    store.buckets[BUCKET][key]["body"] = store.buckets[BUCKET][key]["body"][:-10]
    # Keep the recorded digests consistent so only the size is wrong.
    doc = json.loads(store.buckets[BUCKET][f"{PREFIX}/manifest.json"]["body"])
    with pytest.raises(VerificationFailure):
        _load(store)
    assert doc["statistics"]["file_count"] == 1
