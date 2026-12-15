"""In-process backup worker and scheduler.

Two daemon threads are started with the API process:

* **Worker** — claims QUEUED jobs one at a time and executes them, routing
  each to the backup or the verification pipeline by job type. A single
  worker keeps the MVP simple, makes "one backup at a time per application"
  easy to guarantee, and matches the single shared recovery environment,
  which can host only one verification at a time.
* **Scheduler** — the single scheduler owner. It periodically enqueues
  backups for policies whose interval has elapsed, skipping any application
  that already has an active backup or job, so a restart cannot produce
  duplicate or overlapping work.
* **Verification scheduler** (Phase 6) — the single owner of verification
  plan execution. It advances running plans one verification at a time
  through the same QUEUED-job path the worker already executes, and
  generates plans for enabled verification policies. It never creates
  backups: a scheduled backup does not imply a scheduled restore test.

Both are deliberately lightweight: durable state lives in SQLite, so an
interrupted run is recovered on the next start rather than held in memory.
"""
from __future__ import annotations

import logging
import os
import socket
import threading
import uuid
from datetime import datetime, timezone

from sqlalchemy import select

from app.config import get_settings
from app.db.session import SessionLocal
from app.models import Application, Backup
from app.models.enums import BACKUP_ACTIVE_STATUSES, BACKUP_FAILED, JOB_TYPE_VERIFICATION
from app.research import service as research_service
from app.scheduling import execution as scheduling_execution
from app.services import backups as backup_service
from app.services import jobs as job_service
from app.services import verification as verification_service

logger = logging.getLogger("control_plane.worker")

WORKER_ID = f"{socket.gethostname()}-{os.getpid()}-{uuid.uuid4().hex[:6]}"


class BackgroundRunner:
    """Owns the worker and scheduler threads for the lifetime of the app."""

    def __init__(self) -> None:
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []

    # -- lifecycle ----------------------------------------------------------

    def start(self) -> None:
        settings = get_settings()
        self._recover_after_restart()

        if settings.backup_worker_enabled:
            self._spawn(self._worker_loop, "rlab-backup-worker")
        else:
            logger.info("Backup worker is disabled by configuration")

        if settings.scheduler_enabled:
            self._spawn(self._scheduler_loop, "rlab-backup-scheduler")
        else:
            logger.info("Backup scheduler is disabled by configuration")

        if settings.verification_scheduler_enabled:
            self._spawn(self._verification_scheduler_loop, "rlab-verification-scheduler")
        else:
            logger.info("Verification scheduler is disabled by configuration")

    def stop(self, timeout: float = 10.0) -> None:
        self._stop.set()
        for thread in self._threads:
            thread.join(timeout=timeout)
        self._threads.clear()

    def _spawn(self, target, name: str) -> None:
        thread = threading.Thread(target=target, name=name, daemon=True)
        thread.start()
        self._threads.append(thread)
        logger.info("Background thread started", extra={"context": {"thread": name}})

    # -- restart recovery ----------------------------------------------------

    def _recover_after_restart(self) -> None:
        """Fail jobs and backups that a previous process left mid-flight.

        An interrupted backup is never left looking QUEUED or RUNNING, and is
        certainly never reported COMPLETED: we do not know what it captured.
        """
        session = SessionLocal()
        try:
            interrupted = job_service.recover_interrupted_jobs(session, WORKER_ID)
            # A verification left mid-flight is INCONCLUSIVE, never failed:
            # we do not know what it would have found.
            interrupted_runs = verification_service.recover_interrupted_runs(session)
            interrupted_research = research_service.recover_interrupted_runs(session)
            # After the runs above: a plan's in-flight verification is now
            # INTERRUPTED, and the plan waits for an operator to resume it.
            interrupted_plans = scheduling_execution.recover_interrupted_plans(session)

            stale_backups = list(
                session.execute(
                    select(Backup).where(Backup.status.in_(BACKUP_ACTIVE_STATUSES))
                ).scalars()
            )
            for backup in stale_backups:
                backup.status = BACKUP_FAILED
                backup.completed_at = datetime.now(timezone.utc)
                backup.error_message = (
                    "The backend restarted while this backup was in progress; the backup "
                    "package is incomplete and must not be treated as a recovery point."
                )
            if stale_backups:
                session.commit()
                logger.warning(
                    "Failed incomplete backups after restart",
                    extra={
                        "context": {
                            "count": len(stale_backups),
                            "backup_ids": [b.backup_id for b in stale_backups],
                        }
                    },
                )
            if (
                interrupted
                or stale_backups
                or interrupted_runs
                or interrupted_research
                or interrupted_plans
            ):
                logger.info(
                    "Restart recovery finished",
                    extra={
                        "context": {
                            "interrupted_jobs": interrupted,
                            "failed_backups": len(stale_backups),
                            "interrupted_verifications": interrupted_runs,
                            "interrupted_research_runs": interrupted_research,
                            "interrupted_verification_plans": interrupted_plans,
                        }
                    },
                )
        except Exception:  # noqa: BLE001 - never block startup
            logger.exception("Restart recovery failed")
            session.rollback()
        finally:
            session.close()

    # -- loops ----------------------------------------------------------------

    def _worker_loop(self) -> None:
        poll = get_settings().backup_worker_poll_seconds
        while not self._stop.is_set():
            session = SessionLocal()
            try:
                job = job_service.claim_next_queued_job(session, WORKER_ID)
                if job is None:
                    session.close()
                    self._stop.wait(poll)
                    continue
                logger.info(
                    "Executing job",
                    extra={
                        "context": {
                            "job_id": job.job_id,
                            "job_type": job.job_type,
                            "backup_id": job.backup_id,
                            "verification_id": job.verification_id,
                        }
                    },
                )
                if job.job_type == JOB_TYPE_VERIFICATION:
                    verification_service.execute_verification_job(session, job)
                else:
                    backup_service.execute_backup_job(session, job)
            except Exception:  # noqa: BLE001 - a worker must not die
                logger.exception("Worker iteration failed")
                try:
                    session.rollback()
                except Exception:  # noqa: BLE001
                    pass
            finally:
                session.close()

    def _scheduler_loop(self) -> None:
        poll = get_settings().scheduler_poll_seconds
        # Give the API a moment to finish starting before the first sweep.
        self._stop.wait(min(poll, 10.0))
        while not self._stop.is_set():
            session = SessionLocal()
            try:
                for policy in backup_service.policies_due(session):
                    application = session.get(Application, policy.application_id)
                    if application is None:
                        continue
                    try:
                        backup, job = backup_service.request_backup(
                            session, application, trigger_type="SCHEDULED"
                        )
                        logger.info(
                            "Scheduled backup enqueued",
                            extra={
                                "context": {
                                    "application_id": application.application_id,
                                    "backup_id": backup.backup_id,
                                    "job_id": job.job_id,
                                    "interval_minutes": policy.schedule_interval_minutes,
                                }
                            },
                        )
                    except backup_service.BackupConflictError:
                        # Another backup started between the check and now.
                        continue
            except Exception:  # noqa: BLE001 - a scheduler must not die
                logger.exception("Backup scheduler iteration failed")
                try:
                    session.rollback()
                except Exception:  # noqa: BLE001
                    pass
            finally:
                session.close()
            self._stop.wait(poll)

    def _verification_scheduler_loop(self) -> None:
        poll = get_settings().verification_scheduler_poll_seconds
        self._stop.wait(min(poll, 10.0))
        while not self._stop.is_set():
            session = SessionLocal()
            try:
                scheduling_execution.generate_scheduled_plans(session)
                scheduling_execution.tick(session)
            except Exception:  # noqa: BLE001 - a scheduler must not die
                logger.exception("Verification scheduler iteration failed")
                try:
                    session.rollback()
                except Exception:  # noqa: BLE001
                    pass
            finally:
                session.close()
            self._stop.wait(poll)


runner = BackgroundRunner()
