"""Dispatch, polling and outcome recording, without a running worker."""
from __future__ import annotations

import pytest

from app.db.session import SessionLocal
from app.models import Backup, Job, JobLog, VerificationCheck, VerificationRun
from app.services import jobs as job_service
from app.services import verification as verification_service
from app.services import verifier_client


def _snapshot(**overrides) -> dict:
    body = {
        "verification_id": "VR-0001",
        "status": "PASSED",
        "stage": "VERIFICATION_FINISHED",
        "failure_category": None,
        "failure_summary": None,
        "backup_readable": True,
        "restore_succeeded": True,
        "application_recovered": True,
        "checks_total": 3,
        "checks_passed": 3,
        "checks_failed": 0,
        "checks_errored": 0,
        "checks_skipped": 0,
        "checks": [
            {
                "check_type": "INTEGRITY",
                "level": 1,
                "name": "Database archive matches its recorded SHA-256",
                "status": "PASSED",
                "expected": "a" * 64,
                "actual": "a" * 64,
                "detail": None,
                "items_checked": 1,
                "items_failed": 0,
                "duration_seconds": 0.5,
            },
            {
                "check_type": "APPLICATION_CONSISTENCY",
                "level": 4,
                "name": "Every invoice record resolves to a restored document",
                "status": "PASSED",
                "expected": "all 20 invoice file references resolve",
                "actual": "20 of 20 resolved",
                "detail": None,
                "items_checked": 20,
                "items_failed": 0,
                "duration_seconds": 0.2,
            },
            {
                "check_type": "APPLICATION_API",
                "level": 5,
                "name": "Invoice documents download through the restored application",
                "status": "PASSED",
                "expected": "all 20 invoice documents download as PDFs",
                "actual": "20 of 20 downloaded successfully",
                "detail": None,
                "items_checked": 20,
                "items_failed": 0,
                "duration_seconds": 3.1,
            },
        ],
        "logs": [],
        "rows_restored": 50,
        "objects_restored": 20,
        "bytes_restored": 65536,
        "database_restore_seconds": 2.0,
        "object_restore_seconds": 4.0,
        "validation_seconds": 1.0,
        "recovery_time_seconds": 12.0,
        "recovery_database_name": "rlab_recovery_" + "0" * 32,
        "recovery_bucket": "rlab-recovery-" + "0" * 32,
        "cleanup_status": "COMPLETED",
        "cleanup_error": None,
    }
    body.update(overrides)
    return body


@pytest.fixture
def queued(client, completed_backup):
    """A queued verification plus its claimed job, ready to execute."""
    response = client.post(f"/api/v1/backups/{completed_backup.backup_id}/verify")
    assert response.status_code == 202
    session = SessionLocal()
    job = job_service.claim_next_queued_job(session, "test-worker")
    assert job is not None
    return session, job, completed_backup.backup_id


def _stub_worker(monkeypatch, snapshot: dict) -> None:
    monkeypatch.setattr(verifier_client, "start", lambda **kwargs: {"status": "QUEUED"})
    monkeypatch.setattr(verifier_client, "poll", lambda _id: snapshot)


def test_a_passing_run_marks_the_backup_verified(queued, monkeypatch):
    session, job, backup_id = queued
    _stub_worker(monkeypatch, _snapshot())
    verification_service.execute_verification_job(session, job)

    run = session.query(VerificationRun).one()
    backup = session.get(Backup, backup_id)
    assert run.status == "PASSED"
    assert backup.verification_status == "VERIFIED"
    assert backup.last_verified_at is not None
    assert backup.last_verification_id == run.verification_id
    assert backup.verification_count == 1
    session.close()


def test_checks_are_persisted_as_evidence(queued, monkeypatch):
    session, job, _ = queued
    _stub_worker(monkeypatch, _snapshot())
    verification_service.execute_verification_job(session, job)

    checks = session.query(VerificationCheck).order_by(VerificationCheck.sequence).all()
    assert len(checks) == 3
    assert checks[0].level == 1
    assert checks[1].check_type == "APPLICATION_CONSISTENCY"
    assert checks[2].items_checked == 20
    session.close()


def test_restore_measurements_are_recorded(queued, monkeypatch):
    session, job, _ = queued
    _stub_worker(monkeypatch, _snapshot())
    verification_service.execute_verification_job(session, job)

    run = session.query(VerificationRun).one()
    assert run.rows_restored == 50
    assert run.objects_restored == 20
    # Measured recovery time, as opposed to the RTO target in the policy.
    assert run.recovery_time_seconds == 12.0
    session.close()


def test_a_failing_run_marks_the_backup_failed(queued, monkeypatch):
    session, job, backup_id = queued
    _stub_worker(
        monkeypatch,
        _snapshot(
            status="FAILED",
            failure_category="MISSING_REFERENCED_OBJECT",
            failure_summary="3 invoices reference a file that was not restored.",
            application_recovered=False,
            checks_failed=1,
            checks_passed=2,
        ),
    )
    verification_service.execute_verification_job(session, job)

    backup = session.get(Backup, backup_id)
    assert backup.verification_status == "VERIFICATION_FAILED"
    # The job succeeded: it produced an answer, even an unwelcome one.
    assert session.get(Job, job.job_id).state == "SUCCEEDED"
    session.close()


def test_a_lab_failure_leaves_the_backup_inconclusive(queued, monkeypatch):
    """An ERROR must never be recorded as evidence against the backup."""
    session, job, backup_id = queued
    _stub_worker(
        monkeypatch,
        _snapshot(
            status="ERROR",
            failure_category="INFRA_RECOVERY_DATABASE_UNAVAILABLE",
            failure_summary="recovery postgres is down",
            backup_readable=None,
            restore_succeeded=None,
            application_recovered=None,
        ),
    )
    verification_service.execute_verification_job(session, job)

    backup = session.get(Backup, backup_id)
    assert backup.verification_status == "INCONCLUSIVE"
    assert backup.last_verified_at is None
    assert session.get(Job, job.job_id).state == "FAILED"
    session.close()


def test_an_unreachable_worker_is_inconclusive_not_failed(queued, monkeypatch):
    session, job, backup_id = queued

    def refuse(**kwargs):
        raise verifier_client.VerifierUnavailableError("connection refused")

    monkeypatch.setattr(verifier_client, "start", refuse)
    verification_service.execute_verification_job(session, job)

    run = session.query(VerificationRun).one()
    backup = session.get(Backup, backup_id)
    assert run.status == "ERROR"
    assert run.failure_category == "INFRA_WORKER_UNAVAILABLE"
    assert backup.verification_status == "INCONCLUSIVE"
    assert "not a finding about the backup" in run.failure_summary
    session.close()


def test_a_busy_worker_is_inconclusive(queued, monkeypatch):
    session, job, backup_id = queued

    def busy(**kwargs):
        raise verifier_client.VerifierBusyError("already running a verification")

    monkeypatch.setattr(verifier_client, "start", busy)
    verification_service.execute_verification_job(session, job)

    run = session.query(VerificationRun).one()
    assert run.status == "ERROR"
    assert session.get(Backup, backup_id).verification_status == "INCONCLUSIVE"
    session.close()


def test_losing_contact_mid_run_is_inconclusive(queued, monkeypatch):
    session, job, backup_id = queued
    monkeypatch.setattr(verifier_client, "start", lambda **kwargs: {"status": "QUEUED"})

    def gone(_id):
        raise verifier_client.VerifierUnavailableError("connection reset")

    monkeypatch.setattr(verifier_client, "poll", gone)
    # Avoid five real sleeps between retries.
    monkeypatch.setattr(verification_service.time, "sleep", lambda _s: None)

    verification_service.execute_verification_job(session, job)
    run = session.query(VerificationRun).one()
    assert run.status == "ERROR"
    assert run.failure_category == "INFRA_WORKER_UNAVAILABLE"
    assert "unknown" in run.failure_summary
    assert session.get(Backup, backup_id).verification_status == "INCONCLUSIVE"
    session.close()


def test_a_transient_poll_blip_does_not_abort_the_run(queued, monkeypatch):
    """One failed poll is not a verdict."""
    session, job, backup_id = queued
    monkeypatch.setattr(verifier_client, "start", lambda **kwargs: {"status": "QUEUED"})
    monkeypatch.setattr(verification_service.time, "sleep", lambda _s: None)

    calls = {"n": 0}

    def flaky(_id):
        calls["n"] += 1
        if calls["n"] <= 2:
            raise verifier_client.VerifierUnavailableError("timeout")
        return _snapshot()

    monkeypatch.setattr(verifier_client, "poll", flaky)
    verification_service.execute_verification_job(session, job)

    assert session.query(VerificationRun).one().status == "PASSED"
    assert session.get(Backup, backup_id).verification_status == "VERIFIED"
    session.close()


def test_stage_transitions_are_logged(queued, monkeypatch):
    session, job, _ = queued
    monkeypatch.setattr(verifier_client, "start", lambda **kwargs: {"status": "QUEUED"})
    monkeypatch.setattr(verification_service.time, "sleep", lambda _s: None)

    stages = iter(
        [
            _snapshot(status="RUNNING", stage="RESTORING_DATABASE"),
            _snapshot(status="RUNNING", stage="VALIDATING_APPLICATION_RELATIONSHIPS"),
            _snapshot(),
        ]
    )
    monkeypatch.setattr(verifier_client, "poll", lambda _id: next(stages))
    verification_service.execute_verification_job(session, job)

    messages = [row.message for row in session.query(JobLog).all()]
    assert any("RESTORING_DATABASE" in m for m in messages)
    assert any("VALIDATING_APPLICATION_RELATIONSHIPS" in m for m in messages)
    session.close()


def test_cleanup_trouble_is_logged_without_changing_the_verdict(queued, monkeypatch):
    session, job, backup_id = queued
    _stub_worker(
        monkeypatch,
        _snapshot(cleanup_status="PARTIAL", cleanup_error="recovery database: still in use"),
    )
    verification_service.execute_verification_job(session, job)

    run = session.query(VerificationRun).one()
    assert run.status == "PASSED"
    assert session.get(Backup, backup_id).verification_status == "VERIFIED"
    assert run.cleanup_status == "PARTIAL"
    messages = [row.message for row in session.query(JobLog).all()]
    assert any("does not change the verification verdict" in m for m in messages)
    session.close()


def test_history_is_kept_across_runs(client, completed_backup, monkeypatch):
    """A backup that verified yesterday and fails today must show both."""
    session = SessionLocal()
    try:
        for index, status in enumerate(("PASSED", "FAILED"), start=1):
            response = client.post(f"/api/v1/backups/{completed_backup.backup_id}/verify")
            assert response.status_code == 202, response.text
            job = job_service.claim_next_queued_job(session, "test-worker")
            _stub_worker(
                monkeypatch,
                _snapshot(
                    status=status,
                    failure_category=None if status == "PASSED" else "CHECKSUM_MISMATCH",
                    failure_summary=None if status == "PASSED" else "archive corrupted",
                ),
            )
            verification_service.execute_verification_job(session, job)
            assert index == index

        runs = session.query(VerificationRun).order_by(VerificationRun.verification_id).all()
        assert [r.status for r in runs] == ["PASSED", "FAILED"]
        backup = session.get(Backup, completed_backup.backup_id)
        assert backup.verification_status == "VERIFICATION_FAILED"
        assert backup.verification_count == 2
        # The earlier success is not erased by the later failure.
        assert backup.last_verified_at is not None
    finally:
        session.close()


def test_restart_recovery_marks_runs_inconclusive(client, completed_backup):
    client.post(f"/api/v1/backups/{completed_backup.backup_id}/verify")
    session = SessionLocal()
    try:
        recovered = verification_service.recover_interrupted_runs(session)
        assert recovered == 1
        run = session.query(VerificationRun).one()
        assert run.status == "INTERRUPTED"
        assert run.cleanup_status == "SKIPPED"
        backup = session.get(Backup, completed_backup.backup_id)
        assert backup.verification_status == "INCONCLUSIVE"
    finally:
        session.close()


def test_statistics_distinguish_inconclusive_from_failed(queued, monkeypatch):
    session, job, _ = queued
    _stub_worker(
        monkeypatch,
        _snapshot(status="ERROR", failure_category="INFRA_TIMEOUT", failure_summary="too slow"),
    )
    verification_service.execute_verification_job(session, job)

    stats = verification_service.statistics(session)
    assert stats["backups_by_readiness"] == {"INCONCLUSIVE": 1}
    assert stats["runs_by_status"] == {"ERROR": 1}
    # An untested backup is not counted as verified.
    assert stats["verified_share"] == 0.0
    session.close()


def test_infrastructure_categories_are_recognised():
    assert verification_service.is_infrastructure_failure("INFRA_TIMEOUT")
    assert verification_service.is_infrastructure_failure("INFRA_WORKER_UNAVAILABLE")
    assert not verification_service.is_infrastructure_failure("CHECKSUM_MISMATCH")
    assert not verification_service.is_infrastructure_failure(None)
