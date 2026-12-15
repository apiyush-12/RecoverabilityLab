"""Backup policy validation, scheduler selection and restart recovery."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.db.session import SessionLocal
from app.models import Backup, BackupPolicy, Job
from app.models.enums import (
    BACKUP_COMPLETED,
    BACKUP_FAILED,
    BACKUP_RUNNING,
    JOB_INTERRUPTED,
    JOB_RUNNING,
    JOB_SUCCEEDED,
)
from app.services import backups as backup_service
from app.services import jobs as job_service

APP_ID = "invoice-management"


def _policy(session, **overrides):
    values = {
        "enabled": True,
        "schedule_interval_minutes": 60,
        "retention_days": 30,
        "rpo_minutes": 60,
        "rto_minutes": 30,
    }
    values.update(overrides)
    return backup_service.upsert_policy(session, APP_ID, values)


# ---------------------------------------------------------------------------
# Policy persistence and validation
# ---------------------------------------------------------------------------


def test_policy_is_created_then_updated(registered_application) -> None:
    session = SessionLocal()
    try:
        created = _policy(session, schedule_interval_minutes=120)
        assert created.enabled is True
        assert created.schedule_interval_minutes == 120

        updated = _policy(session, schedule_interval_minutes=30, enabled=False)
        assert updated.id == created.id, "upsert must not create a duplicate policy row"
        assert updated.schedule_interval_minutes == 30
        assert updated.enabled is False

        assert session.query(BackupPolicy).count() == 1
    finally:
        session.close()


def test_policy_api_round_trip(client, registered_application) -> None:
    assert client.get(f"/api/v1/applications/{APP_ID}/backup-policy").status_code == 404

    payload = {
        "enabled": True,
        "schedule_interval_minutes": 90,
        "retention_days": 14,
        "rpo_minutes": 90,
        "rto_minutes": 45,
    }
    put = client.put(f"/api/v1/applications/{APP_ID}/backup-policy", json=payload)
    assert put.status_code == 200, put.text
    body = put.json()
    assert body["schedule_interval_minutes"] == 90
    assert body["retention_days"] == 14
    # Phase 2 stores retention but performs no destructive cleanup.
    assert body["retention_enforced"] is False

    fetched = client.get(f"/api/v1/applications/{APP_ID}/backup-policy").json()
    assert fetched["rpo_minutes"] == 90 and fetched["rto_minutes"] == 45


@pytest.mark.parametrize(
    "field,value",
    [
        ("schedule_interval_minutes", 4),      # below the 5-minute floor
        ("schedule_interval_minutes", 100000), # above the weekly ceiling
        ("retention_days", 0),
        ("rpo_minutes", 0),
        ("rto_minutes", 0),
        ("retention_days", -5),
    ],
)
def test_invalid_policy_values_are_rejected(client, registered_application, field, value) -> None:
    payload = {
        "enabled": True,
        "schedule_interval_minutes": 60,
        "retention_days": 30,
        "rpo_minutes": 60,
        "rto_minutes": 30,
    }
    payload[field] = value
    assert client.put(f"/api/v1/applications/{APP_ID}/backup-policy", json=payload).status_code == 422


def test_policy_for_unknown_application_is_404(client) -> None:
    assert client.get("/api/v1/applications/nope/backup-policy").status_code == 404
    assert (
        client.put(
            "/api/v1/applications/nope/backup-policy",
            json={
                "enabled": True,
                "schedule_interval_minutes": 60,
                "retention_days": 30,
                "rpo_minutes": 60,
                "rto_minutes": 30,
            },
        ).status_code
        == 404
    )


# ---------------------------------------------------------------------------
# Scheduler selection
# ---------------------------------------------------------------------------


def test_disabled_policy_is_never_due(registered_application) -> None:
    session = SessionLocal()
    try:
        _policy(session, enabled=False)
        assert backup_service.policies_due(session) == []
    finally:
        session.close()


def test_enabled_policy_with_no_history_is_due(registered_application) -> None:
    session = SessionLocal()
    try:
        _policy(session)
        due = backup_service.policies_due(session)
        assert [p.application_id for p in due] == [APP_ID]
    finally:
        session.close()


def _insert_backup(session, *, created_at, status=BACKUP_COMPLETED, backup_id="BK-9001"):
    backup = Backup(
        backup_id=backup_id,
        application_id=APP_ID,
        backup_type="FULL",
        trigger_type="SCHEDULED",
        status=status,
        verification_status="UNTESTED",
        consistency_mode="COORDINATED_WRITE_PAUSE",
        backup_method="pg_dump_custom_format",
        repository_bucket="recoverability-backups",
        repository_prefix=f"applications/{APP_ID}/{backup_id}",
        database_type="postgresql",
        application_criticality="high",
        created_at=created_at,
        completed_at=created_at,
        total_size_bytes=1000,
        file_count=3,
    )
    session.add(backup)
    session.commit()
    return backup


def test_policy_is_not_due_before_the_interval_elapses(registered_application) -> None:
    session = SessionLocal()
    try:
        _policy(session, schedule_interval_minutes=60)
        _insert_backup(session, created_at=datetime.now(timezone.utc) - timedelta(minutes=10))
        assert backup_service.policies_due(session) == []
    finally:
        session.close()


def test_policy_is_due_once_the_interval_has_elapsed(registered_application) -> None:
    session = SessionLocal()
    try:
        _policy(session, schedule_interval_minutes=60)
        _insert_backup(session, created_at=datetime.now(timezone.utc) - timedelta(minutes=61))
        assert [p.application_id for p in backup_service.policies_due(session)] == [APP_ID]
    finally:
        session.close()


def test_a_failed_backup_still_counts_as_an_attempt(registered_application) -> None:
    """The interval runs from the last attempt, so failures do not hot-loop."""
    session = SessionLocal()
    try:
        _policy(session, schedule_interval_minutes=60)
        _insert_backup(
            session,
            created_at=datetime.now(timezone.utc) - timedelta(minutes=5),
            status=BACKUP_FAILED,
        )
        assert backup_service.policies_due(session) == []
    finally:
        session.close()


def test_an_active_backup_suppresses_scheduling(registered_application) -> None:
    """This is what stops duplicate or overlapping scheduled jobs."""
    session = SessionLocal()
    try:
        _policy(session, schedule_interval_minutes=5)
        _insert_backup(
            session,
            created_at=datetime.now(timezone.utc) - timedelta(hours=5),
            status=BACKUP_RUNNING,
            backup_id="BK-9002",
        )
        assert backup_service.policies_due(session) == []
    finally:
        session.close()


def test_an_active_job_suppresses_scheduling(registered_application) -> None:
    session = SessionLocal()
    try:
        _policy(session, schedule_interval_minutes=5)
        _insert_backup(session, created_at=datetime.now(timezone.utc) - timedelta(hours=5))
        job_service.create_job(
            session,
            job_type="BACKUP",
            application_id=APP_ID,
            backup_id=None,
            trigger_type="MANUAL",
        )
        session.commit()
        assert backup_service.policies_due(session) == []
    finally:
        session.close()


# ---------------------------------------------------------------------------
# Job claiming and restart recovery
# ---------------------------------------------------------------------------


def test_a_job_can_only_be_claimed_once(registered_application) -> None:
    session = SessionLocal()
    try:
        backup_service.request_backup(session, registered_application)
        first = job_service.claim_next_queued_job(session, "worker-a")
        assert first is not None
        assert job_service.claim_next_queued_job(session, "worker-b") is None
    finally:
        session.close()


def test_claiming_records_the_owning_worker(registered_application) -> None:
    session = SessionLocal()
    try:
        backup_service.request_backup(session, registered_application)
        job = job_service.claim_next_queued_job(session, "worker-a")
        assert job.worker_id == "worker-a"
        assert job.state == JOB_RUNNING
        assert job.started_at is not None
    finally:
        session.close()


def test_interrupted_jobs_are_marked_not_completed(registered_application) -> None:
    session = SessionLocal()
    try:
        backup_service.request_backup(session, registered_application)
        job = job_service.claim_next_queued_job(session, "old-worker")
        assert job.state == JOB_RUNNING

        # A new process starts up and finds the stale RUNNING job.
        recovered = job_service.recover_interrupted_jobs(session, "new-worker")
        assert recovered == 1

        session.expire_all()
        refreshed = session.get(Job, job.job_id)
        assert refreshed.state == JOB_INTERRUPTED
        assert refreshed.state != JOB_SUCCEEDED
        assert refreshed.finished_at is not None
        assert "did not complete" in refreshed.error_message
    finally:
        session.close()


def test_recovery_leaves_a_live_workers_job_alone(registered_application) -> None:
    session = SessionLocal()
    try:
        backup_service.request_backup(session, registered_application)
        job = job_service.claim_next_queued_job(session, "worker-live")
        assert job_service.recover_interrupted_jobs(session, "worker-live") == 0
        session.expire_all()
        assert session.get(Job, job.job_id).state == JOB_RUNNING
    finally:
        session.close()


def test_recovery_logs_the_interruption(registered_application) -> None:
    session = SessionLocal()
    try:
        backup_service.request_backup(session, registered_application)
        job = job_service.claim_next_queued_job(session, "old-worker")
        job_service.recover_interrupted_jobs(session, "new-worker")
        logs = job_service.get_job_logs(session, job.job_id)
        assert any(entry.severity == "ERROR" and "INTERRUPTED" in entry.message for entry in logs)
    finally:
        session.close()
