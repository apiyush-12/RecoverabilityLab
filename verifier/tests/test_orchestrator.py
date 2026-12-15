"""Feature 7: verdict classification, timeouts and cleanup scoping."""
from __future__ import annotations

import pytest

from app import orchestrator
from app.orchestrator import (
    STATUS_ERROR,
    STATUS_FAILED,
    STATUS_PASSED,
    Deadline,
    RunState,
    VerificationRequest,
)
from app.results import InfrastructureFailure, VerificationFailure
from app.safety import new_resource_token, recovery_bucket_name, recovery_database_name
from tests.fakes import FakeS3


def _state() -> RunState:
    return RunState(
        request=VerificationRequest(
            verification_id="VR-0001",
            backup_id="BK-0001",
            application_id="APP-0001",
            repository_bucket="recoverability-backups",
            repository_prefix="APP-0001/BK-0001",
        )
    )


def test_a_bad_backup_produces_failed(monkeypatch):
    def boom(**kwargs):
        raise VerificationFailure("CHECKSUM_MISMATCH", "the archive is corrupted")

    monkeypatch.setattr(orchestrator, "_run_pipeline_body", boom)
    state = _state()
    orchestrator.execute(state)

    assert state.status == STATUS_FAILED
    assert state.failure_category == "CHECKSUM_MISMATCH"
    assert "corrupted" in state.failure_summary


def test_a_broken_lab_produces_error_not_failed(monkeypatch):
    """The distinction this whole design turns on."""

    def boom(**kwargs):
        raise InfrastructureFailure(
            "INFRA_RECOVERY_DATABASE_UNAVAILABLE", "recovery postgres is down"
        )

    monkeypatch.setattr(orchestrator, "_run_pipeline_body", boom)
    state = _state()
    orchestrator.execute(state)

    assert state.status == STATUS_ERROR
    assert state.failure_category == "INFRA_RECOVERY_DATABASE_UNAVAILABLE"
    assert "not the backup" in " ".join(entry["message"] for entry in state.logs)


def test_an_unexpected_exception_produces_error_not_failed(monkeypatch):
    """A bug in the worker must never be charged to the backup."""

    def boom(**kwargs):
        raise KeyError("unexpected")

    monkeypatch.setattr(orchestrator, "_run_pipeline_body", boom)
    state = _state()
    orchestrator.execute(state)

    assert state.status == STATUS_ERROR
    assert state.failure_category == "INFRA_UNEXPECTED_ERROR"


def test_execute_never_raises(monkeypatch):
    def boom(**kwargs):
        raise SystemError("catastrophe")

    monkeypatch.setattr(orchestrator, "_run_pipeline_body", boom)
    state = _state()
    orchestrator.execute(state)  # must not raise
    assert state.terminal


def test_a_run_always_reaches_a_verdict(monkeypatch):
    """A pipeline that returns without deciding is itself an error."""

    def silent(**kwargs):
        return None

    monkeypatch.setattr(orchestrator, "_run_pipeline_body", silent)
    state = _state()
    orchestrator.execute(state)
    assert state.status == STATUS_ERROR
    assert "without reaching a verdict" in state.failure_summary


def test_passing_run_records_duration(monkeypatch):
    def succeed(*, state, **kwargs):
        state.status = STATUS_PASSED

    monkeypatch.setattr(orchestrator, "_run_pipeline_body", succeed)
    state = _state()
    orchestrator.execute(state)
    assert state.status == STATUS_PASSED
    assert state.duration_seconds is not None
    assert state.completed_at is not None


def test_deadline_raises_an_infrastructure_timeout():
    deadline = Deadline(-1)
    with pytest.raises(InfrastructureFailure) as exc:
        deadline.check("RESTORING_DATABASE")
    assert exc.value.category == "INFRA_TIMEOUT"
    assert "RESTORING_DATABASE" in exc.value.summary


def test_deadline_passes_while_budget_remains():
    Deadline(60).check("RESTORING_DATABASE")  # must not raise


@pytest.mark.parametrize(
    "check_type,expected",
    [
        ("INTEGRITY", "CHECKSUM_MISMATCH"),
        ("FILE_FORMAT", "FILE_FORMAT_INVALID"),
        ("DATABASE_RESTORE", "DATABASE_RESTORE_FAILED"),
        ("OBJECT_RESTORE", "OBJECT_RESTORE_FAILED"),
        ("DATABASE", "DATABASE_VALIDATION_FAILED"),
        ("APPLICATION_CONSISTENCY", "MISSING_REFERENCED_OBJECT"),
        ("APPLICATION_API", "APPLICATION_API_FAILED"),
    ],
)
def test_failure_categories_name_the_failing_level(check_type, expected):
    assert orchestrator._category_for(check_type) == expected


def test_cleanup_removes_only_this_runs_resources(tmp_path, monkeypatch):
    token = new_resource_token()
    database_name = recovery_database_name(token)
    bucket = recovery_bucket_name(token)

    recovery = FakeS3()
    recovery.buckets["company-invoices"] = {"real.pdf": {"body": b"x", "content_type": ""}}
    recovery.buckets[bucket] = {"invoices/INV-001.pdf": {"body": b"y", "content_type": ""}}

    dropped: list[str] = []
    monkeypatch.setattr(orchestrator.pg_restore, "drop_recovery_database", dropped.append)

    work_dir = tmp_path / "VR-0001"
    work_dir.mkdir()
    (work_dir / "scratch.tmp").write_bytes(b"temp")

    state = _state()
    orchestrator._cleanup(
        state=state,
        recovery_client=recovery,
        database_name=database_name,
        recovery_bucket=bucket,
        app_handle=None,
        connection=None,
        work_dir=str(work_dir),
    )

    assert state.cleanup_status == "COMPLETED"
    assert dropped == [database_name]
    assert bucket not in recovery.buckets
    assert "company-invoices" in recovery.buckets
    assert not work_dir.exists()


def test_cleanup_failure_does_not_change_the_verdict(tmp_path, monkeypatch):
    """Failing to tidy the lab says nothing about the backup."""
    token = new_resource_token()
    database_name = recovery_database_name(token)

    def refuse(_name):
        raise RuntimeError("could not drop the database")

    monkeypatch.setattr(orchestrator.pg_restore, "drop_recovery_database", refuse)

    state = _state()
    state.status = STATUS_PASSED
    orchestrator._cleanup(
        state=state,
        recovery_client=None,
        database_name=database_name,
        recovery_bucket=None,
        app_handle=None,
        connection=None,
        work_dir=str(tmp_path / "missing"),
    )

    assert state.status == STATUS_PASSED
    assert state.cleanup_status == "PARTIAL"
    assert "recovery database" in state.cleanup_error


def test_cleanup_closes_the_database_connection(tmp_path, monkeypatch):
    from tests.fakes import FakeConnection

    monkeypatch.setattr(orchestrator.pg_restore, "drop_recovery_database", lambda _n: None)
    connection = FakeConnection(
        tables={}, foreign_keys=set(), row_counts={}, invoices=[]
    )
    state = _state()
    orchestrator._cleanup(
        state=state,
        recovery_client=None,
        database_name=None,
        recovery_bucket=None,
        app_handle=None,
        connection=connection,
        work_dir=str(tmp_path / "nothing"),
    )
    assert connection.closed


def test_all_fifteen_stages_are_declared():
    """The stage list is the report's spine; a gap would hide a step."""
    stages = [
        orchestrator.STAGE_QUEUED,
        orchestrator.STAGE_VALIDATING_BACKUP,
        orchestrator.STAGE_VALIDATING_MANIFEST,
        orchestrator.STAGE_PREPARING_ENVIRONMENT,
        orchestrator.STAGE_VERIFYING_ARCHIVE,
        orchestrator.STAGE_RESTORING_DATABASE,
        orchestrator.STAGE_RESTORING_OBJECTS,
        orchestrator.STAGE_VALIDATING_FILE_INTEGRITY,
        orchestrator.STAGE_VALIDATING_FILE_FORMATS,
        orchestrator.STAGE_VALIDATING_DATABASE,
        orchestrator.STAGE_VALIDATING_RELATIONSHIPS,
        orchestrator.STAGE_TESTING_APPLICATION,
        orchestrator.STAGE_GENERATING_REPORT,
        orchestrator.STAGE_CLEANING_UP,
        orchestrator.STAGE_FINISHED,
    ]
    assert len(set(stages)) == 15


def test_snapshot_is_json_serialisable():
    import json

    state = _state()
    json.dumps(state.snapshot())
