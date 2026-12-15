"""Coordinated backup workflow: lifecycle, ordering, failure cleanup.

The repository, pg_dump and object engines are replaced with fakes, so the
orchestration logic itself is exercised end to end without Docker.
"""
from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from app.db.session import SessionLocal
from app.models import Application, Backup, Job
from app.models.enums import (
    BACKUP_COMPLETED,
    BACKUP_FAILED,
    BACKUP_QUEUED,
    JOB_FAILED,
    JOB_SUCCEEDED,
    STAGE_COMPLETED,
    STAGE_FAILED,
)
from app.services import backups as backup_service
from app.services import coordination, jobs as job_service, manifest as manifest_service
from app.services import object_backup, pg_backup, repository
from app.services.object_backup import BackedUpObject, ObjectBackupError, ObjectBackupResult
from app.services.pg_backup import DatabaseArchive, DatabaseBackupError

ARCHIVE_BYTES = b"PGDMP fake archive" * 50


class FakePauseClient:
    """Records the pause/resume calls the orchestrator makes."""

    def __init__(self, fail_on_pause: bool = False) -> None:
        self.calls: list[str] = []
        self.fail_on_pause = fail_on_pause

    @property
    def configured(self) -> bool:
        return True

    def pause(self, *, lease_seconds, drain_timeout_seconds, reason):
        self.calls.append("pause")
        if self.fail_on_pause:
            raise coordination.CoordinationError("application refused the write pause")
        from datetime import datetime, timedelta, timezone

        return coordination.WritePause(
            token="tok",
            lease_expires_at=datetime.now(timezone.utc) + timedelta(seconds=lease_seconds),
        )

    def resume(self, pause):
        self.calls.append("resume")
        return True


@pytest.fixture()
def fake_engines(monkeypatch, tmp_path):
    """Replace all external I/O with in-memory fakes."""
    state = {
        "uploaded": {},
        "json": {},
        "pause_client": FakePauseClient(),
        "object_result": None,
        "upload_order": [],
    }

    def fake_create_archive(connection, destination, **_kw):
        Path(destination).parent.mkdir(parents=True, exist_ok=True)
        Path(destination).write_bytes(ARCHIVE_BYTES)
        return DatabaseArchive(
            path=Path(destination),
            size_bytes=len(ARCHIVE_BYTES),
            sha256=hashlib.sha256(ARCHIVE_BYTES).hexdigest(),
            server_version="16.6",
        )

    def fake_back_up_objects(connection, bucket, app_id, backup_id, *, work_dir, progress=None):
        if state["object_result"] is not None:
            result = state["object_result"]
            if isinstance(result, Exception):
                raise result
            return result
        objects = [
            BackedUpObject(
                source_key=f"invoices/INV-{i:03d}.pdf",
                backup_key=repository.object_backup_key(
                    app_id, backup_id, f"invoices/INV-{i:03d}.pdf"
                ),
                size_bytes=100 * i,
                content_type="application/pdf",
                sha256=hashlib.sha256(f"inv{i}".encode()).hexdigest(),
            )
            for i in (1, 2, 3)
        ]
        return ObjectBackupResult(objects=objects, warnings=[])

    monkeypatch.setattr(backup_service, "create_database_archive", fake_create_archive)
    monkeypatch.setattr(backup_service, "back_up_objects", fake_back_up_objects)
    monkeypatch.setattr(repository, "ensure_repository_bucket", lambda: None)
    monkeypatch.setattr(repository, "assert_prefix_unused", lambda a, b: None)
    monkeypatch.setattr(
        repository,
        "upload_file",
        lambda path, key, content_type=None: (
            state["uploaded"].__setitem__(key, Path(path).read_bytes()),
            state["upload_order"].append(key),
        )[0],
    )

    def fake_put_json(key, payload):
        state["json"][key] = payload
        state["upload_order"].append(key)
        return len(str(payload))

    monkeypatch.setattr(repository, "put_json", fake_put_json)
    # Phase 4 made build_client take the application's health-check reference
    # so a second protected application can be coordinated; the stub accepts
    # and ignores it.
    def fake_build_client(health_check_ref=None):
        return state["pause_client"]

    monkeypatch.setattr(coordination, "build_client", fake_build_client)
    monkeypatch.setattr(backup_service.coordination, "build_client", fake_build_client)
    monkeypatch.setattr(backup_service, "read_application_schema_version", lambda ref: "tables:3:ab")
    # Point the capture workspace at the test's tmp_path. Patching the
    # settings *instance* is what takes effect; the class attribute is
    # shadowed by the pydantic-populated instance value.
    monkeypatch.setattr(backup_service.get_settings(), "backup_work_dir", str(tmp_path))
    return state


def _run(application: Application) -> tuple[Backup, Job]:
    session = SessionLocal()
    try:
        backup, job = backup_service.request_backup(session, application, trigger_type="MANUAL")
        claimed = job_service.claim_next_queued_job(session, "test-worker")
        assert claimed is not None and claimed.job_id == job.job_id
        backup_service.execute_backup_job(session, claimed)
        session.expire_all()
        return session.get(Backup, backup.backup_id), session.get(Job, job.job_id)
    finally:
        session.close()


# ---------------------------------------------------------------------------
# Happy path
# ---------------------------------------------------------------------------


def test_successful_backup_reaches_completed(registered_application, fake_engines) -> None:
    backup, job = _run(registered_application)
    assert backup.status == BACKUP_COMPLETED
    assert job.state == JOB_SUCCEEDED
    assert job.stage == STAGE_COMPLETED


def test_completed_backup_is_never_marked_verified(registered_application, fake_engines) -> None:
    backup, _ = _run(registered_application)
    assert backup.verification_status == "UNTESTED"


def test_sizes_and_counts_are_recorded(registered_application, fake_engines) -> None:
    backup, _ = _run(registered_application)
    assert backup.database_size_bytes == len(ARCHIVE_BYTES)
    assert backup.database_sha256 == hashlib.sha256(ARCHIVE_BYTES).hexdigest()
    assert backup.object_storage_size_bytes == 100 + 200 + 300
    assert backup.total_size_bytes == len(ARCHIVE_BYTES) + 600
    assert backup.file_count == 3
    assert backup.warning_count == 0
    assert backup.duration_seconds is not None and backup.duration_seconds >= 0


def test_manifest_is_uploaded_last(registered_application, fake_engines) -> None:
    """The manifest marks completeness, so nothing may follow it."""
    _run(registered_application)
    order = fake_engines["upload_order"]
    manifest_index = next(i for i, key in enumerate(order) if key.endswith("manifest.json"))
    assert manifest_index == len(order) - 1
    checksums_index = next(i for i, key in enumerate(order) if key.endswith("checksums.json"))
    assert checksums_index < manifest_index
    assert any(key.endswith("database.dump") for key in order[:checksums_index])


def test_stored_manifest_validates(registered_application, fake_engines) -> None:
    backup, _ = _run(registered_application)
    document = fake_engines["json"][backup.manifest_location]
    manifest_service.validate_manifest(document)
    assert document["backup_id"] == backup.backup_id
    assert document["consistency_mode"] == "COORDINATED_WRITE_PAUSE"


def test_writes_are_paused_and_always_resumed(registered_application, fake_engines) -> None:
    _run(registered_application)
    assert fake_engines["pause_client"].calls == ["pause", "resume"]


def test_job_logs_record_every_stage(registered_application, fake_engines) -> None:
    _, job = _run(registered_application)
    session = SessionLocal()
    try:
        stages = [entry.stage for entry in job_service.get_job_logs(session, job.job_id)]
    finally:
        session.close()
    for expected in (
        "VALIDATING_CONFIGURATION",
        "ACQUIRING_LOCK",
        "PAUSING_WRITES",
        "BACKING_UP_DATABASE",
        "BACKING_UP_OBJECTS",
        "GENERATING_MANIFEST",
        "FINALIZING_BACKUP",
        "COMPLETED",
    ):
        assert expected in stages, f"missing stage {expected}"


def test_temporary_working_directory_is_removed(registered_application, fake_engines, tmp_path) -> None:
    # Guard: the fixture must really be redirecting the capture workspace,
    # otherwise this test would pass without observing anything.
    assert backup_service.get_settings().backup_work_dir == str(tmp_path)

    _run(registered_application)
    leftovers = [p for p in Path(tmp_path).glob("BK-*") if p.is_dir()]
    assert leftovers == [], f"work directories left behind: {leftovers}"


# ---------------------------------------------------------------------------
# Metadata
# ---------------------------------------------------------------------------


def test_first_backup_has_no_comparison_metadata(registered_application, fake_engines) -> None:
    backup, _ = _run(registered_application)
    assert backup.previous_backup_id is None
    assert backup.size_change_bytes is None
    assert backup.size_change_ratio is None
    assert backup.file_count_change is None


def test_second_backup_compares_against_the_first(registered_application, fake_engines) -> None:
    first, _ = _run(registered_application)

    # Make the second capture larger so a real delta is produced.
    fake_engines["object_result"] = ObjectBackupResult(
        objects=[
            BackedUpObject(
                source_key="invoices/INV-001.pdf",
                backup_key="k",
                size_bytes=1000,
                content_type="application/pdf",
                sha256="d" * 64,
            )
        ],
        warnings=[],
    )
    second, _ = _run(registered_application)

    assert second.previous_backup_id == first.backup_id
    assert second.size_change_bytes == second.total_size_bytes - first.total_size_bytes
    assert second.file_count_change == second.file_count - first.file_count
    assert second.size_change_ratio == pytest.approx(
        second.total_size_bytes / first.total_size_bytes, rel=1e-6
    )


def test_ml_metadata_contains_no_predictions(registered_application, fake_engines) -> None:
    backup, _ = _run(registered_application)
    metadata = backup_service.collect_ml_metadata(backup)
    assert metadata["file_count"] == 3
    assert metadata["application_criticality"] == "high"
    assert metadata["consistency_mode"] == "COORDINATED_WRITE_PAUSE"
    for forbidden in ("failure_probability", "uncertainty", "risk_score", "verdict", "label"):
        assert forbidden not in metadata


def test_warnings_are_counted_and_stored(registered_application, fake_engines) -> None:
    fake_engines["object_result"] = ObjectBackupResult(
        objects=[
            BackedUpObject(
                source_key="invoices/INV-001.pdf",
                backup_key="k",
                size_bytes=10,
                content_type="application/pdf",
                sha256="e" * 64,
            )
        ],
        warnings=["object changed size during capture"],
    )
    backup, _ = _run(registered_application)
    assert backup.warning_count == 1


# ---------------------------------------------------------------------------
# Failure handling
# ---------------------------------------------------------------------------


def test_database_failure_marks_backup_failed_and_resumes_writes(
    registered_application, fake_engines, monkeypatch
) -> None:
    def boom(*_a, **_kw):
        raise DatabaseBackupError("pg_dump exited with code 1")

    monkeypatch.setattr(backup_service, "create_database_archive", boom)
    backup, job = _run(registered_application)

    assert backup.status == BACKUP_FAILED
    assert job.state == JOB_FAILED
    assert job.stage == STAGE_FAILED
    assert "pg_dump" in backup.error_message
    assert fake_engines["pause_client"].calls == ["pause", "resume"]


def test_object_failure_marks_backup_failed(registered_application, fake_engines) -> None:
    fake_engines["object_result"] = ObjectBackupError("2 of 20 object(s) could not be backed up")
    backup, job = _run(registered_application)
    assert backup.status == BACKUP_FAILED
    assert job.state == JOB_FAILED
    assert backup.manifest_location is None, "a failed backup must have no manifest"


def test_failed_backup_writes_no_manifest(registered_application, fake_engines) -> None:
    fake_engines["object_result"] = ObjectBackupError("copy failed")
    _run(registered_application)
    assert not any(key.endswith("manifest.json") for key in fake_engines["json"])


def test_coordination_failure_aborts_before_any_capture(
    registered_application, fake_engines
) -> None:
    fake_engines["pause_client"] = FakePauseClient(fail_on_pause=True)
    backup, job = _run(registered_application)
    assert backup.status == BACKUP_FAILED
    assert job.state == JOB_FAILED
    assert "write pause" in backup.error_message
    assert fake_engines["uploaded"] == {}


def test_existing_package_prefix_is_refused(
    registered_application, fake_engines, monkeypatch
) -> None:
    """A backup must never overwrite an existing package."""

    def already_there(_app, _backup):
        raise repository.BackupAlreadyExistsError("package already exists; refusing to overwrite")

    monkeypatch.setattr(repository, "assert_prefix_unused", already_there)
    backup, job = _run(registered_application)
    assert backup.status == BACKUP_FAILED
    assert "refusing to overwrite" in backup.error_message


def test_failure_cleans_up_the_working_directory(
    registered_application, fake_engines, tmp_path, monkeypatch
) -> None:
    monkeypatch.setattr(
        backup_service,
        "create_database_archive",
        lambda *a, **k: (_ for _ in ()).throw(DatabaseBackupError("boom")),
    )
    _run(registered_application)
    assert [p for p in Path(tmp_path).glob("BK-*") if p.is_dir()] == []


# ---------------------------------------------------------------------------
# Concurrency
# ---------------------------------------------------------------------------


def test_second_backup_request_is_rejected_while_one_is_active(
    registered_application, fake_engines
) -> None:
    session = SessionLocal()
    try:
        backup_service.request_backup(session, registered_application)
        with pytest.raises(backup_service.BackupConflictError):
            backup_service.request_backup(session, registered_application)
    finally:
        session.close()


def test_queued_backup_blocks_a_new_request(registered_application, fake_engines) -> None:
    session = SessionLocal()
    try:
        backup, _ = backup_service.request_backup(session, registered_application)
        assert backup.status == BACKUP_QUEUED
        assert backup_service.active_backup(session, registered_application.application_id)
    finally:
        session.close()


def test_a_new_backup_is_allowed_after_the_previous_finishes(
    registered_application, fake_engines
) -> None:
    first, _ = _run(registered_application)
    assert first.status == BACKUP_COMPLETED
    second, _ = _run(registered_application)
    assert second.status == BACKUP_COMPLETED
    assert second.backup_id != first.backup_id


def test_in_process_lock_rejects_an_overlapping_run() -> None:
    with backup_service.application_lock("app-x"):
        with pytest.raises(backup_service.BackupConflictError):
            with backup_service.application_lock("app-x"):
                pass


def test_lock_is_released_after_a_failure() -> None:
    with pytest.raises(RuntimeError):
        with backup_service.application_lock("app-y"):
            raise RuntimeError("boom")
    # Must be acquirable again.
    with backup_service.application_lock("app-y"):
        pass
