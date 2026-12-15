"""Durable job records, progress logging and restart recovery."""
from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.models import Job, JobLog
from app.models.enums import (
    JOB_INTERRUPTED,
    JOB_QUEUED,
    JOB_RUNNING,
    SEVERITY_ERROR,
    SEVERITY_INFO,
    SEVERITY_WARNING,
    STAGE_FAILED,
    STAGE_QUEUED,
)

logger = logging.getLogger("control_plane.jobs")

MAX_MESSAGE_LENGTH = 2000


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def new_job_id() -> str:
    return f"JOB-{uuid.uuid4().hex[:12]}"


def create_job(
    session: Session,
    *,
    job_type: str,
    application_id: str,
    backup_id: str | None,
    trigger_type: str,
) -> Job:
    job = Job(
        job_id=new_job_id(),
        job_type=job_type,
        application_id=application_id,
        backup_id=backup_id,
        state=JOB_QUEUED,
        stage=STAGE_QUEUED,
        trigger_type=trigger_type,
    )
    session.add(job)
    return job


def add_log(
    session: Session,
    job: Job,
    *,
    stage: str,
    message: str,
    severity: str = SEVERITY_INFO,
    backup_id: str | None = None,
) -> JobLog:
    """Append a sanitized progress line.

    Messages are truncated so a verbose driver error cannot bloat the
    database, and callers are responsible for passing already-sanitized text.
    """
    entry = JobLog(
        job_id=job.job_id,
        backup_id=backup_id or job.backup_id,
        stage=stage,
        severity=severity if severity in (SEVERITY_INFO, SEVERITY_WARNING, SEVERITY_ERROR)
        else SEVERITY_INFO,
        message=message[:MAX_MESSAGE_LENGTH],
    )
    session.add(entry)
    return entry


def claim_next_queued_job(session: Session, worker_id: str) -> Job | None:
    """Atomically claim the oldest queued job for this worker.

    The conditional UPDATE is what makes the claim safe: if another worker
    took the job first, the update affects zero rows and we try again.
    """
    while True:
        candidate = session.execute(
            select(Job.job_id)
            .where(Job.state == JOB_QUEUED)
            .order_by(Job.created_at, Job.job_id)
            .limit(1)
        ).scalar_one_or_none()
        if candidate is None:
            return None

        now = _utcnow()
        claimed = session.execute(
            update(Job)
            .where(Job.job_id == candidate, Job.state == JOB_QUEUED)
            .values(
                state=JOB_RUNNING,
                worker_id=worker_id,
                started_at=now,
                heartbeat_at=now,
            )
        )
        session.commit()
        if claimed.rowcount == 1:
            return session.get(Job, candidate)
        # Someone else claimed it between the select and the update.


def heartbeat(session: Session, job: Job, stage: str | None = None) -> None:
    job.heartbeat_at = _utcnow()
    if stage is not None:
        job.stage = stage
    session.commit()


def finish_job(
    session: Session, job: Job, *, state: str, stage: str, error_message: str | None = None
) -> None:
    job.state = state
    job.stage = stage
    job.finished_at = _utcnow()
    job.error_message = error_message[:MAX_MESSAGE_LENGTH] if error_message else None
    session.commit()


def recover_interrupted_jobs(session: Session, worker_id: str) -> int:
    """Mark jobs left RUNNING by a previous process as INTERRUPTED.

    A job that was running when the process died did not complete. Saying so
    explicitly is the point: an interrupted job is never reported as
    successful, and its backup is failed alongside it by the caller.
    """
    stale = list(
        session.execute(
            select(Job).where(Job.state == JOB_RUNNING, Job.worker_id != worker_id)
        ).scalars()
    )
    for job in stale:
        job.state = JOB_INTERRUPTED
        job.stage = STAGE_FAILED
        job.finished_at = _utcnow()
        job.error_message = (
            "The worker process stopped while this job was running; the job did not complete."
        )
        add_log(
            session,
            job,
            stage=STAGE_FAILED,
            severity=SEVERITY_ERROR,
            message="Job marked INTERRUPTED after a backend restart.",
        )
    if stale:
        session.commit()
        logger.warning(
            "Marked interrupted jobs after restart",
            extra={"context": {"count": len(stale), "job_ids": [j.job_id for j in stale]}},
        )
    return len(stale)


def list_jobs(
    session: Session,
    *,
    application_id: str | None = None,
    state: str | None = None,
    limit: int = 100,
) -> list[Job]:
    query = select(Job).order_by(Job.created_at.desc()).limit(min(limit, 500))
    if application_id:
        query = query.where(Job.application_id == application_id)
    if state:
        query = query.where(Job.state == state)
    return list(session.execute(query).scalars())


def get_job(session: Session, job_id: str) -> Job | None:
    return session.get(Job, job_id)


def get_job_logs(session: Session, job_id: str) -> list[JobLog]:
    return list(
        session.execute(
            select(JobLog).where(JobLog.job_id == job_id).order_by(JobLog.id)
        ).scalars()
    )


def get_logs_for_backup(session: Session, backup_id: str) -> list[JobLog]:
    return list(
        session.execute(
            select(JobLog).where(JobLog.backup_id == backup_id).order_by(JobLog.id)
        ).scalars()
    )


def has_active_job(session: Session, application_id: str) -> bool:
    return (
        session.execute(
            select(Job.job_id)
            .where(
                Job.application_id == application_id,
                Job.state.in_((JOB_QUEUED, JOB_RUNNING)),
            )
            .limit(1)
        ).scalar_one_or_none()
        is not None
    )
