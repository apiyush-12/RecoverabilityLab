"""Recovery verification: request, dispatch, poll and record.

Phase 2 could say a backup *was created*. This module is what lets the system
say a backup *can be recovered* -- and, just as importantly, when it cannot
say either.

Three outcomes are kept distinct throughout, because collapsing them is the
failure mode this project studies:

* ``PASSED``/``FAILED`` are findings about the backup.
* ``ERROR`` means the verification lab failed. A backup is left
  ``INCONCLUSIVE``, never marked bad.
* ``INTERRUPTED`` means the control plane restarted mid-run and genuinely
  does not know what happened.
"""
from __future__ import annotations

import logging
import time
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import Backup, Job, VerificationCheck, VerificationRun
from app.models.enums import (
    BACKUP_COMPLETED,
    CHECK_STATUSES,
    INFRASTRUCTURE_FAILURE_CATEGORIES,
    JOB_FAILED,
    JOB_SUCCEEDED,
    JOB_TYPE_VERIFICATION,
    READINESS_INCONCLUSIVE,
    READINESS_VERIFIED,
    READINESS_VERIFYING,
    RUN_STATUS_TO_READINESS,
    SEVERITY_ERROR,
    SEVERITY_INFO,
    SEVERITY_WARNING,
    VERIFICATION_ACTIVE_STATUSES,
    VERIFICATION_ERROR,
    VERIFICATION_FAILED,
    VERIFICATION_INTERRUPTED,
    VERIFICATION_PASSED,
    VERIFICATION_QUEUED,
    VERIFICATION_RUNNING,
    VSTAGE_CLEANING_UP,
    VSTAGE_FINISHED,
    VSTAGE_QUEUED,
)
from app.services import jobs, verifier_client

logger = logging.getLogger("control_plane.verification")

MAX_MESSAGE_LENGTH = 2000


class VerificationRequestError(RuntimeError):
    """The verification could not be accepted."""


class VerificationConflictError(VerificationRequestError):
    """A verification is already queued or running for this backup."""


class BackupNotEligibleError(VerificationRequestError):
    """The backup cannot be verified in its current state."""


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


# ---------------------------------------------------------------------------
# Requesting a verification
# ---------------------------------------------------------------------------


def _next_verification_id(session: Session) -> str:
    count = session.execute(select(func.count()).select_from(VerificationRun)).scalar_one()
    return f"VR-{count + 1:04d}"


def active_run(session: Session, backup_id: str) -> VerificationRun | None:
    return session.execute(
        select(VerificationRun)
        .where(
            VerificationRun.backup_id == backup_id,
            VerificationRun.status.in_(VERIFICATION_ACTIVE_STATUSES),
        )
        .limit(1)
    ).scalar_one_or_none()


def any_active_run(session: Session) -> VerificationRun | None:
    """Any run in flight anywhere.

    The recovery environment is a single shared lab, so two runs at once
    could not be attributed to one backup each.
    """
    return session.execute(
        select(VerificationRun)
        .where(VerificationRun.status.in_(VERIFICATION_ACTIVE_STATUSES))
        .limit(1)
    ).scalar_one_or_none()


def assert_eligible(backup: Backup) -> None:
    """Only a completed backup can be verified.

    A failed or in-flight backup has no complete package to restore, and
    attempting one would produce a FAILED verification that looks like
    evidence about a recovery point that never existed.
    """
    if backup.status != BACKUP_COMPLETED:
        raise BackupNotEligibleError(
            f"backup '{backup.backup_id}' has status {backup.status}; only COMPLETED "
            "backups can be verified"
        )
    if not backup.manifest_location:
        raise BackupNotEligibleError(
            f"backup '{backup.backup_id}' has no manifest recorded, so there is no "
            "complete package to restore"
        )


def request_verification(
    session: Session,
    backup: Backup,
    *,
    trigger_type: str = "MANUAL",
    before_commit: Callable[[VerificationRun], None] | None = None,
) -> tuple[VerificationRun, Job]:
    """Create the QUEUED run and its job. Performs no I/O.

    ``before_commit`` lets a caller record its own reference to the run in
    the same transaction that creates it, so a crash cannot leave a run that
    the caller does not know it dispatched.
    """
    assert_eligible(backup)

    if active_run(session, backup.backup_id) is not None:
        raise VerificationConflictError(
            f"a verification is already queued or running for backup '{backup.backup_id}'"
        )
    busy = any_active_run(session)
    if busy is not None:
        raise VerificationConflictError(
            f"verification {busy.verification_id} is already using the recovery "
            "environment; it serves one run at a time"
        )

    for attempt in range(5):
        verification_id = _next_verification_id(session)
        run = VerificationRun(
            verification_id=verification_id,
            backup_id=backup.backup_id,
            application_id=backup.application_id,
            status=VERIFICATION_QUEUED,
            stage=VSTAGE_QUEUED,
            trigger_type=trigger_type,
        )
        session.add(run)
        job = jobs.create_job(
            session,
            job_type=JOB_TYPE_VERIFICATION,
            application_id=backup.application_id,
            backup_id=backup.backup_id,
            trigger_type=trigger_type,
        )
        job.verification_id = verification_id
        job.stage = VSTAGE_QUEUED
        jobs.add_log(
            session,
            job,
            stage=VSTAGE_QUEUED,
            message=(
                f"Verification {verification_id} queued for backup {backup.backup_id} "
                f"({trigger_type.lower()} trigger)."
            ),
            backup_id=backup.backup_id,
        )
        # The backup is now under test. This is not a claim about its
        # recoverability, only that an answer is being produced.
        backup.verification_status = READINESS_VERIFYING
        try:
            if before_commit is not None:
                # Insert the run first, so the caller's reference to it does
                # not reach the database ahead of the row it points at.
                session.flush()
                before_commit(run)
            session.commit()
        except IntegrityError:
            session.rollback()
            if attempt == 4:
                raise VerificationRequestError(
                    "could not allocate a unique verification id"
                ) from None
            continue
        session.refresh(run)
        session.refresh(job)
        logger.info(
            "Verification requested",
            extra={
                "context": {
                    "verification_id": verification_id,
                    "backup_id": backup.backup_id,
                    "job_id": job.job_id,
                }
            },
        )
        return run, job

    raise VerificationRequestError("could not allocate a unique verification id")


# ---------------------------------------------------------------------------
# Executing a verification job
# ---------------------------------------------------------------------------


def execute_verification_job(session: Session, job: Job) -> None:
    """Dispatch to the worker, follow the run, and record the outcome."""
    settings = get_settings()
    run = session.get(VerificationRun, job.verification_id) if job.verification_id else None
    if run is None:
        jobs.finish_job(
            session,
            job,
            state=JOB_FAILED,
            stage=VSTAGE_FINISHED,
            error_message="the verification record for this job is missing",
        )
        return

    backup = session.get(Backup, run.backup_id)
    if backup is None:
        _finalise(
            session,
            run,
            job,
            status=VERIFICATION_ERROR,
            failure_category="INFRA_UNEXPECTED_ERROR",
            failure_summary="the backup record disappeared before verification started",
        )
        return

    run.status = VERIFICATION_RUNNING
    run.started_at = _utcnow()
    session.commit()

    if not settings.verification_enabled:
        _finalise(
            session,
            run,
            job,
            status=VERIFICATION_ERROR,
            failure_category="INFRA_WORKER_UNAVAILABLE",
            failure_summary="verification is disabled in this deployment's configuration",
        )
        return

    try:
        verifier_client.start(
            verification_id=run.verification_id,
            backup_id=run.backup_id,
            application_id=run.application_id,
            repository_bucket=backup.repository_bucket,
            repository_prefix=backup.repository_prefix,
            database_sha256=backup.database_sha256,
            file_count=backup.file_count,
        )
    except verifier_client.VerifierBusyError as exc:
        _log(session, job, run, f"Verification could not start: {exc}", SEVERITY_WARNING)
        _finalise(
            session,
            run,
            job,
            status=VERIFICATION_ERROR,
            failure_category="INFRA_WORKER_UNAVAILABLE",
            failure_summary=str(exc),
        )
        return
    except verifier_client.VerifierUnavailableError as exc:
        _log(session, job, run, f"Verification could not start: {exc}", SEVERITY_ERROR)
        _finalise(
            session,
            run,
            job,
            status=VERIFICATION_ERROR,
            failure_category="INFRA_WORKER_UNAVAILABLE",
            failure_summary=(
                f"{exc}. The backup was not tested; this is not a finding about the backup."
            ),
        )
        return

    _log(session, job, run, f"Verification {run.verification_id} dispatched to the worker.")
    snapshot = _follow(session, job, run, settings)
    if snapshot is None:
        return
    _record_snapshot(session, run, snapshot)
    _finalise(
        session,
        run,
        job,
        status=snapshot.get("status", VERIFICATION_ERROR),
        failure_category=snapshot.get("failure_category"),
        failure_summary=snapshot.get("failure_summary"),
    )


def _follow(
    session: Session, job: Job, run: VerificationRun, settings
) -> dict[str, Any] | None:
    """Poll the worker until the run finishes or the budget runs out."""
    # A margin over the worker's own budget, so the worker's timeout wins and
    # produces a precise category instead of a generic one from this side.
    deadline = time.monotonic() + settings.verification_timeout_seconds + 120
    last_stage = run.stage
    consecutive_errors = 0

    while time.monotonic() < deadline:
        try:
            snapshot = verifier_client.poll(run.verification_id)
            consecutive_errors = 0
        except verifier_client.VerifierUnavailableError as exc:
            consecutive_errors += 1
            # One blip is not a verdict. Several in a row means the worker is
            # gone, and the run's outcome is genuinely unknown.
            if consecutive_errors >= 5:
                _log(session, job, run, f"Lost contact with the worker: {exc}", SEVERITY_ERROR)
                _finalise(
                    session,
                    run,
                    job,
                    status=VERIFICATION_ERROR,
                    failure_category="INFRA_WORKER_UNAVAILABLE",
                    failure_summary=(
                        f"Lost contact with the verification worker: {exc}. The outcome "
                        "for this backup is unknown."
                    ),
                )
                return None
            time.sleep(settings.verifier_poll_seconds)
            continue

        stage = snapshot.get("stage") or run.stage
        if stage != last_stage:
            run.stage = stage
            job.stage = stage
            jobs.heartbeat(session, job, stage=stage)
            _log(session, job, run, f"Verification stage: {stage}")
            last_stage = stage
        else:
            jobs.heartbeat(session, job)

        if snapshot.get("status") in (
            VERIFICATION_PASSED,
            VERIFICATION_FAILED,
            VERIFICATION_ERROR,
        ):
            return snapshot

        time.sleep(settings.verifier_poll_seconds)

    _log(session, job, run, "Verification exceeded its time budget.", SEVERITY_ERROR)
    _finalise(
        session,
        run,
        job,
        status=VERIFICATION_ERROR,
        failure_category="INFRA_TIMEOUT",
        failure_summary=(
            "The verification did not finish within its time budget. The backup was "
            "not proven either way."
        ),
    )
    return None


def _record_snapshot(session: Session, run: VerificationRun, snapshot: dict[str, Any]) -> None:
    """Persist checks and measurements from the worker's report."""
    run.backup_readable = snapshot.get("backup_readable")
    run.restore_succeeded = snapshot.get("restore_succeeded")
    run.application_recovered = snapshot.get("application_recovered")
    run.rows_restored = snapshot.get("rows_restored")
    run.objects_restored = snapshot.get("objects_restored")
    run.bytes_restored = snapshot.get("bytes_restored")
    run.database_restore_seconds = snapshot.get("database_restore_seconds")
    run.object_restore_seconds = snapshot.get("object_restore_seconds")
    run.validation_seconds = snapshot.get("validation_seconds")
    run.recovery_time_seconds = snapshot.get("recovery_time_seconds")
    run.recovery_database_name = snapshot.get("recovery_database_name")
    run.recovery_bucket = snapshot.get("recovery_bucket")
    run.cleanup_status = snapshot.get("cleanup_status") or "PENDING"
    run.cleanup_error = _truncate(snapshot.get("cleanup_error"))

    # Replace rather than append, so a retried poll cannot duplicate evidence.
    for existing in list(run.checks):
        session.delete(existing)
    session.flush()

    for index, item in enumerate(snapshot.get("checks") or []):
        status = item.get("status")
        session.add(
            VerificationCheck(
                verification_id=run.verification_id,
                sequence=index,
                check_type=_truncate(item.get("check_type"), 40) or "INTEGRITY",
                level=_clamp_level(item.get("level")),
                name=_truncate(item.get("name"), 200) or "unnamed check",
                status=status if status in CHECK_STATUSES else "ERROR",
                expected=_truncate(item.get("expected")),
                actual=_truncate(item.get("actual")),
                detail=_truncate(item.get("detail")),
                items_checked=item.get("items_checked"),
                items_failed=item.get("items_failed"),
                duration_seconds=item.get("duration_seconds"),
            )
        )

    counts = {
        "total": snapshot.get("checks_total"),
        "passed": snapshot.get("checks_passed"),
        "failed": snapshot.get("checks_failed"),
        "errored": snapshot.get("checks_errored"),
        "skipped": snapshot.get("checks_skipped"),
    }
    run.checks_total = int(counts["total"] or 0)
    run.checks_passed = int(counts["passed"] or 0)
    run.checks_failed = int(counts["failed"] or 0)
    run.checks_errored = int(counts["errored"] or 0)
    run.checks_skipped = int(counts["skipped"] or 0)
    session.commit()


def _clamp_level(value: Any) -> int:
    try:
        level = int(value)
    except (TypeError, ValueError):
        return 1
    return min(5, max(1, level))


def _truncate(value: Any, limit: int = MAX_MESSAGE_LENGTH) -> str | None:
    if value is None:
        return None
    text = str(value)
    return text[:limit]


def _log(
    session: Session,
    job: Job,
    run: VerificationRun,
    message: str,
    severity: str = SEVERITY_INFO,
) -> None:
    jobs.add_log(
        session,
        job,
        stage=run.stage,
        message=_truncate(message) or "",
        severity=severity,
        backup_id=run.backup_id,
    )
    session.commit()


def _finalise(
    session: Session,
    run: VerificationRun,
    job: Job,
    *,
    status: str,
    failure_category: str | None,
    failure_summary: str | None,
) -> None:
    """Close out the run, the job and the backup's readiness, together."""
    now = _utcnow()
    run.status = status
    run.stage = VSTAGE_FINISHED
    run.completed_at = now
    run.failure_category = _truncate(failure_category, 60)
    run.failure_summary = _truncate(failure_summary)
    if run.started_at is not None:
        started = run.started_at
        if started.tzinfo is None:
            started = started.replace(tzinfo=timezone.utc)
        run.duration_seconds = round((now - started).total_seconds(), 3)

    backup = session.get(Backup, run.backup_id)
    if backup is not None:
        backup.verification_status = RUN_STATUS_TO_READINESS.get(
            status, READINESS_INCONCLUSIVE
        )
        backup.last_verification_id = run.verification_id
        backup.last_verification_at = now
        backup.verification_count = (backup.verification_count or 0) + 1
        if status == VERIFICATION_PASSED:
            backup.last_verified_at = now

    job_state = JOB_SUCCEEDED if status in (VERIFICATION_PASSED, VERIFICATION_FAILED) else JOB_FAILED
    jobs.add_log(
        session,
        job,
        stage=VSTAGE_FINISHED,
        message=_truncate(
            f"Verification {run.verification_id} finished with status {status}."
            + (f" {failure_summary}" if failure_summary else "")
        )
        or "",
        severity=SEVERITY_INFO if status == VERIFICATION_PASSED else SEVERITY_WARNING,
        backup_id=run.backup_id,
    )
    if run.cleanup_status in ("PARTIAL", "FAILED"):
        jobs.add_log(
            session,
            job,
            stage=VSTAGE_CLEANING_UP,
            message=_truncate(
                "Recovery environment cleanup did not fully succeed: "
                f"{run.cleanup_error}. This does not change the verification verdict."
            )
            or "",
            severity=SEVERITY_WARNING,
            backup_id=run.backup_id,
        )
    session.commit()

    # The job succeeded whenever it produced an answer, even an unwelcome
    # one. It failed only when no answer could be produced.
    jobs.finish_job(
        session,
        job,
        state=job_state,
        stage=VSTAGE_FINISHED,
        error_message=run.failure_summary if job_state == JOB_FAILED else None,
    )
    logger.info(
        "Verification finished",
        extra={
            "context": {
                "verification_id": run.verification_id,
                "backup_id": run.backup_id,
                "status": status,
                "failure_category": run.failure_category,
            }
        },
    )


# ---------------------------------------------------------------------------
# Restart recovery
# ---------------------------------------------------------------------------


def recover_interrupted_runs(session: Session) -> int:
    """Close out runs a previous process left in flight.

    The outcome is genuinely unknown, so the backup becomes INCONCLUSIVE.
    Marking it VERIFIED or VERIFICATION_FAILED would be an invention.
    """
    stale = list(
        session.execute(
            select(VerificationRun).where(
                VerificationRun.status.in_(VERIFICATION_ACTIVE_STATUSES)
            )
        ).scalars()
    )
    now = _utcnow()
    for run in stale:
        run.status = VERIFICATION_INTERRUPTED
        run.stage = VSTAGE_FINISHED
        run.completed_at = now
        run.failure_category = "INTERRUPTED"
        run.failure_summary = (
            "The control plane restarted while this verification was running, so its "
            "outcome is unknown. The backup has not been proven either way."
        )
        # Resources in the lab may survive the restart; say so rather than
        # claiming a clean environment.
        if run.cleanup_status == "PENDING":
            run.cleanup_status = "SKIPPED"
        backup = session.get(Backup, run.backup_id)
        if backup is not None and backup.verification_status == READINESS_VERIFYING:
            backup.verification_status = READINESS_INCONCLUSIVE
            backup.last_verification_id = run.verification_id
            backup.last_verification_at = now
    if stale:
        session.commit()
        logger.warning(
            "Interrupted verification runs recovered after restart",
            extra={"context": {"count": len(stale)}},
        )
    return len(stale)


# ---------------------------------------------------------------------------
# Queries
# ---------------------------------------------------------------------------


def list_runs(
    session: Session,
    *,
    backup_id: str | None = None,
    application_id: str | None = None,
    status: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> list[VerificationRun]:
    stmt = select(VerificationRun)
    if backup_id:
        stmt = stmt.where(VerificationRun.backup_id == backup_id)
    if application_id:
        stmt = stmt.where(VerificationRun.application_id == application_id)
    if status:
        stmt = stmt.where(VerificationRun.status == status)
    stmt = (
        stmt.order_by(VerificationRun.queued_at.desc(), VerificationRun.verification_id.desc())
        .limit(min(max(limit, 1), 200))
        .offset(max(offset, 0))
    )
    return list(session.execute(stmt).scalars())


def get_run(session: Session, verification_id: str) -> VerificationRun | None:
    return session.get(VerificationRun, verification_id)


def get_checks(session: Session, verification_id: str) -> list[VerificationCheck]:
    return list(
        session.execute(
            select(VerificationCheck)
            .where(VerificationCheck.verification_id == verification_id)
            .order_by(VerificationCheck.sequence, VerificationCheck.id)
        ).scalars()
    )


def statistics(session: Session) -> dict[str, Any]:
    """Fleet-level recovery readiness.

    ``inconclusive`` is reported separately from ``failed`` on purpose: a
    dashboard that folds lab outages into failures would overstate how much
    is known.
    """
    rows = session.execute(
        select(Backup.verification_status, func.count()).group_by(Backup.verification_status)
    ).all()
    by_readiness = {status: count for status, count in rows}

    run_rows = session.execute(
        select(VerificationRun.status, func.count()).group_by(VerificationRun.status)
    ).all()
    by_run_status = {status: count for status, count in run_rows}

    total_backups = sum(by_readiness.values())
    verified = by_readiness.get(READINESS_VERIFIED, 0)
    tested = sum(
        by_readiness.get(key, 0)
        for key in RUN_STATUS_TO_READINESS.values()
        if key != READINESS_INCONCLUSIVE
    )

    durations = session.execute(
        select(func.avg(VerificationRun.recovery_time_seconds)).where(
            VerificationRun.status == VERIFICATION_PASSED,
            VerificationRun.recovery_time_seconds.is_not(None),
        )
    ).scalar()

    return {
        "backups_total": total_backups,
        "backups_by_readiness": by_readiness,
        "runs_by_status": by_run_status,
        "runs_total": sum(by_run_status.values()),
        # Share of backups proven recoverable, out of all backups -- not out
        # of the ones that happened to be tested, which would flatter the
        # number.
        "verified_share": round(verified / total_backups, 4) if total_backups else None,
        "untested_count": total_backups - tested - by_readiness.get(READINESS_INCONCLUSIVE, 0),
        "average_recovery_time_seconds": round(durations, 3) if durations else None,
    }


def is_infrastructure_failure(category: str | None) -> bool:
    return category in INFRASTRUCTURE_FAILURE_CATEGORIES
