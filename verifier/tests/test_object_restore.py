"""Feature 5: restoring objects into the isolated recovery bucket."""
from __future__ import annotations

import hashlib

import pytest

from app import object_restore
from app.results import InfrastructureFailure, VerificationFailure
from app.safety import new_resource_token, recovery_bucket_name
from tests.fakes import FakeS3

REPO = "recoverability-backups"
PREFIX = "APP-0001/BK-0001"


@pytest.fixture
def recovery_bucket() -> str:
    return recovery_bucket_name(new_resource_token())


def _objects(store: FakeS3, count: int = 3) -> dict:
    entries = {}
    for index in range(count):
        source_key = f"invoices/INV-{index:03d}.pdf"
        body = b"%PDF-1.4 invoice " + bytes([index]) * 512
        backup_key = f"{PREFIX}/objects/{source_key}"
        store.seed(REPO, backup_key, body, "application/pdf")
        entries[source_key] = {
            "backup_key": backup_key,
            "sha256": hashlib.sha256(body).hexdigest(),
            "size_bytes": len(body),
            "content_type": "application/pdf",
        }
    return entries


def test_objects_restore_under_their_original_keys(tmp_path, recovery_bucket):
    """Original keys are what make levels 4 and 5 test the real lookup path."""
    store = FakeS3()
    recovery = FakeS3()
    entries = _objects(store)
    object_restore.create_recovery_bucket(recovery, recovery_bucket)

    result = object_restore.restore_objects(
        source_client=store,
        recovery_client=recovery,
        repository_bucket=REPO,
        objects=entries,
        recovery_bucket=recovery_bucket,
        work_dir=str(tmp_path),
    )

    assert result.count == 3
    assert not result.problems
    assert result.keys() == set(entries)
    for source_key in entries:
        assert source_key in recovery.buckets[recovery_bucket]


def test_restored_bytes_are_identical(tmp_path, recovery_bucket):
    store = FakeS3()
    recovery = FakeS3()
    entries = _objects(store, count=2)
    object_restore.create_recovery_bucket(recovery, recovery_bucket)

    object_restore.restore_objects(
        source_client=store,
        recovery_client=recovery,
        repository_bucket=REPO,
        objects=entries,
        recovery_bucket=recovery_bucket,
        work_dir=str(tmp_path),
    )
    for source_key, entry in entries.items():
        assert recovery.digest(recovery_bucket, source_key) == entry["sha256"]


def test_corrupted_source_object_is_reported_not_restored(tmp_path, recovery_bucket):
    store = FakeS3()
    recovery = FakeS3()
    entries = _objects(store, count=2)
    object_restore.create_recovery_bucket(recovery, recovery_bucket)

    victim = "invoices/INV-000.pdf"
    store.buckets[REPO][entries[victim]["backup_key"]]["body"] = b"corrupted"

    result = object_restore.restore_objects(
        source_client=store,
        recovery_client=recovery,
        repository_bucket=REPO,
        objects=entries,
        recovery_bucket=recovery_bucket,
        work_dir=str(tmp_path),
    )
    assert result.count == 1
    assert len(result.problems) == 1
    # A corrupted object must never reach the recovery bucket.
    assert victim not in recovery.buckets.get(recovery_bucket, {})

    with pytest.raises(VerificationFailure) as exc:
        object_restore.raise_if_unrecoverable(result, len(entries))
    assert exc.value.category == "OBJECT_RESTORE_FAILED"


def test_object_missing_from_the_package_is_a_finding(tmp_path, recovery_bucket):
    store = FakeS3()
    recovery = FakeS3()
    entries = _objects(store, count=2)
    object_restore.create_recovery_bucket(recovery, recovery_bucket)
    del store.buckets[REPO][entries["invoices/INV-001.pdf"]["backup_key"]]

    result = object_restore.restore_objects(
        source_client=store,
        recovery_client=recovery,
        repository_bucket=REPO,
        objects=entries,
        recovery_bucket=recovery_bucket,
        work_dir=str(tmp_path),
    )
    assert result.count == 1
    assert any("missing from the backup package" in p for p in result.problems)


def test_repository_outage_mid_restore_is_an_error(tmp_path, recovery_bucket):
    store = FakeS3()
    recovery = FakeS3()
    entries = _objects(store, count=2)
    object_restore.create_recovery_bucket(recovery, recovery_bucket)
    store.fail_on.add(entries["invoices/INV-000.pdf"]["backup_key"])

    with pytest.raises(InfrastructureFailure) as exc:
        object_restore.restore_objects(
            source_client=store,
            recovery_client=recovery,
            repository_bucket=REPO,
            objects=entries,
            recovery_bucket=recovery_bucket,
            work_dir=str(tmp_path),
        )
    assert exc.value.category == "INFRA_REPOSITORY_UNAVAILABLE"


def test_restore_refuses_a_bucket_it_did_not_generate(tmp_path):
    store = FakeS3()
    with pytest.raises(ValueError):
        object_restore.restore_objects(
            source_client=store,
            recovery_client=FakeS3(),
            repository_bucket=REPO,
            objects={},
            recovery_bucket="company-invoices",
            work_dir=str(tmp_path),
        )


def test_cleanup_refuses_a_production_bucket():
    """The guard that makes cleanup safe by construction."""
    recovery = FakeS3()
    recovery.buckets["company-invoices"] = {"invoices/real.pdf": {"body": b"x", "content_type": ""}}
    with pytest.raises(ValueError):
        object_restore.delete_recovery_bucket(recovery, "company-invoices")
    assert "company-invoices" in recovery.buckets
    assert recovery.deleted == []


def test_cleanup_removes_only_the_runs_bucket(tmp_path, recovery_bucket):
    store = FakeS3()
    recovery = FakeS3()
    other = recovery_bucket_name(new_resource_token())
    recovery.buckets["company-invoices"] = {"keep.pdf": {"body": b"x", "content_type": ""}}
    recovery.buckets[other] = {"other-run.pdf": {"body": b"y", "content_type": ""}}

    entries = _objects(store, count=2)
    object_restore.create_recovery_bucket(recovery, recovery_bucket)
    object_restore.restore_objects(
        source_client=store,
        recovery_client=recovery,
        repository_bucket=REPO,
        objects=entries,
        recovery_bucket=recovery_bucket,
        work_dir=str(tmp_path),
    )

    removed = object_restore.delete_recovery_bucket(recovery, recovery_bucket)
    assert removed == 2
    assert recovery_bucket not in recovery.buckets
    assert "company-invoices" in recovery.buckets
    assert other in recovery.buckets


def test_temporary_files_are_cleaned_up(tmp_path, recovery_bucket):
    store = FakeS3()
    recovery = FakeS3()
    entries = _objects(store, count=3)
    object_restore.create_recovery_bucket(recovery, recovery_bucket)
    object_restore.restore_objects(
        source_client=store,
        recovery_client=recovery,
        repository_bucket=REPO,
        objects=entries,
        recovery_bucket=recovery_bucket,
        work_dir=str(tmp_path),
    )
    assert list(tmp_path.glob("*.obj")) == []


def test_read_back_catches_a_truncated_upload(tmp_path, recovery_bucket, monkeypatch):
    """An upload that silently truncated must not look like a success."""
    store = FakeS3()
    recovery = FakeS3()
    entries = _objects(store, count=1)
    object_restore.create_recovery_bucket(recovery, recovery_bucket)

    original = recovery.upload_fileobj

    def truncating_upload(Fileobj, Bucket, Key, ExtraArgs=None):  # noqa: N803
        data = Fileobj.read()
        recovery.seed(Bucket, Key, data[: len(data) // 2])

    monkeypatch.setattr(recovery, "upload_fileobj", truncating_upload)
    result = object_restore.restore_objects(
        source_client=store,
        recovery_client=recovery,
        repository_bucket=REPO,
        objects=entries,
        recovery_bucket=recovery_bucket,
        work_dir=str(tmp_path),
    )
    assert result.count == 0
    assert any("read back" in p for p in result.problems)
    assert original is not None
