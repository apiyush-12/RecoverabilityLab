"""Backup orchestration: the coordinated capture workflow and its metadata."""
from __future__ import annotations

import logging
import shutil
import tempfile
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import (
    get_backup_repository,
    get_database_registry,
    get_settings,
    get_storage_registry,
)
from app.models import Application, Backup, BackupPolicy, Job
from app.models.enums import (
    BACKUP_ACTIVE_STATUSES,
    BACKUP_COMPLETED,
    BACKUP_FAILED,
    BACKUP_METHOD_PG_DUMP,
    BACKUP_QUEUED,
    BACKUP_RUNNING,
    CONSISTENCY_COORDINATED,
    JOB_FAILED,
    JOB_SUCCEEDED,
    JOB_TYPE_BACKUP,
    SEVERITY_ERROR,
    SEVERITY_INFO,
    SEVERITY_WARNING,
    STAGE_ACQUIRING_LOCK,
    STAGE_BACKING_UP_DATABASE,
    STAGE_BACKING_UP_OBJECTS,
    STAGE_COMPLETED,
    STAGE_FAILED,
    STAGE_FINALIZING,
    STAGE_GENERATING_MANIFEST,
    STAGE_PAUSING_WRITES,
    STAGE_VALIDATING,
    VERIFICATION_UNTESTED,
)
from app.services import coordination, jobs, manifest as manifest_service, repository
from app.services.object_backup import ObjectBackupError, back_up_objects
from app.services.pg_backup import DatabaseBackupError, create_database_archive

logger = logging.getLogger("control_plane.backups")


class BackupRequestError(RuntimeError):
    """Raised when a backup cannot be accepted."""


class BackupConflictError(BackupRequestError):
    """Raised when another backup is already active for the application."""


# ---------------------------------------------------------------------------
# Per-application in-process lock
# ---------------------------------------------------------------------------

_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()


def _lock_for(application_id: str) -> threading.Lock:
    with _locks_guard:
        return _locks.setdefault(application_id, threading.Lock())


@contextmanager
def application_lock(application_id: str, timeout: float = 0.0):
    """Hold the per-application backup lock, or fail immediately.

    The database-level guard (no other QUEUED/RUNNING backup) is the durable
    protection across restarts; this lock additionally serializes concurrent
    threads inside one process.
    """
    lock = _lock_for(application_id)
    acquired = lock.acquire(timeout=timeout) if timeout > 0 else lock.acquire(blocking=False)
    if not acquired:
        raise BackupConflictError(
            f"another backup is already running for application '{application_id}'"
        )
    try:
        yield
    finally:
        lock.release()


# ---------------------------------------------------------------------------
# Backup id allocation and request handling
# ---------------------------------------------------------------------------


def _next_backup_id(session: Session) -> str:
    count = session.execute(select(func.count()).select_from(Backup)).scalar_one()
    return f"BK-{count + 1:04d}"


def active_backup(session: Session, application_id: str) -> Backup | None:
    return session.execute(
        select(Backup)
        .where(
            Backup.application_id == application_id,
            Backup.status.in_(BACKUP_ACTIVE_STATUSES),
        )
        .limit(1)
    ).scalar_one_or_none()


def request_backup(
    session: Session, application: Application, *, trigger_type: str = "MANUAL"
) -> tuple[Backup, Job]:
    """Create the QUEUED backup and its job. Does not perform any I/O.

    Returns immediately so the HTTP caller is never blocked on the capture.
    """
    if active_backup(session, application.application_id) is not None:
        raise BackupConflictError(
            f"a backup is already queued or running for application "
            f"'{application.application_id}'"
        )

    connection = get_backup_repository()

    for attempt in range(5):
        backup_id = _next_backup_id(session)
        backup = Backup(
            backup_id=backup_id,
            application_id=application.application_id,
            backup_type="FULL",
            trigger_type=trigger_type,
            status=BACKUP_QUEUED,
            verification_status=VERIFICATION_UNTESTED,
            consistency_mode=CONSISTENCY_COORDINATED,
            backup_method=BACKUP_METHOD_PG_DUMP,
            repository_bucket=connection.default_bucket,
            repository_prefix=repository.backup_prefix(application.application_id, backup_id),
            database_type=application.database_type,
            application_criticality=application.criticality,
        )
        session.add(backup)
        job = jobs.create_job(
            session,
            job_type=JOB_TYPE_BACKUP,
            application_id=application.application_id,
            backup_id=backup_id,
            trigger_type=trigger_type,
        )
        jobs.add_log(
            session,
            job,
            stage="QUEUED",
            message=f"Backup {backup_id} queued ({trigger_type.lower()} trigger).",
            backup_id=backup_id,
        )
        try:
            session.commit()
        except IntegrityError:
            session.rollback()
            if attempt == 4:
                raise BackupRequestError("could not allocate a unique backup id") from None
            continue
        session.refresh(backup)
        session.refresh(job)
        logger.info(
            "Backup requested",
            extra={
                "context": {
                    "backup_id": backup_id,
                    "job_id": job.job_id,
                    "application_id": application.application_id,
                    "trigger_type": trigger_type,
                }
            },
        )
        return backup, job

    raise BackupRequestError("could not allocate a unique backup id")


# ---------------------------------------------------------------------------
# Metadata collection
# ---------------------------------------------------------------------------


def previous_completed_backup(
    session: Session, application_id: str, before_backup_id: str
) -> Backup | None:
    return session.execute(
        select(Backup)
        .where(
            Backup.application_id == application_id,
            Backup.status == BACKUP_COMPLETED,
            Backup.backup_id != before_backup_id,
        )
        .order_by(Backup.completed_at.desc())
        .limit(1)
    ).scalar_one_or_none()


def apply_comparison_metadata(session: Session, backup: Backup) -> None:
    """Record size and file-count deltas against the previous backup.

    When there is no previous completed backup the delta fields stay NULL —
    an explicitly unavailable value. They are never filled with a misleading
    zero.
    """
    previous = previous_completed_backup(session, backup.application_id, backup.backup_id)
    if previous is None or previous.total_size_bytes is None:
        backup.previous_backup_id = None
        backup.size_change_bytes = None
        backup.size_change_ratio = None
        backup.file_count_change = None
        return

    backup.previous_backup_id = previous.backup_id
    current_total = backup.total_size_bytes or 0
    backup.size_change_bytes = current_total - previous.total_size_bytes
    backup.size_change_ratio = (
        round(current_total / previous.total_size_bytes, 6)
        if previous.total_size_bytes > 0
        else None
    )
    backup.file_count_change = backup.file_count - previous.file_count


def read_application_schema_version(database_ref: str) -> str | None:
    """Best-effort read of the protected application's schema version.

    The demo application does not maintain a migration version table, so this
    reports the sorted table list digest instead of inventing a version.
    Returns None when it cannot be determined.
    """
    try:
        from sqlalchemy import create_engine, text

        connection = get_database_registry()[database_ref]
        engine = create_engine(
            connection.sqlalchemy_url, connect_args={"connect_timeout": 10}, pool_pre_ping=False
        )
        try:
            with engine.connect() as conn:
                rows = conn.execute(
                    text(
                        "SELECT table_name FROM information_schema.tables "
                        "WHERE table_schema = 'public' ORDER BY table_name"
                    )
                ).scalars()
                tables = list(rows)
        finally:
            engine.dispose()
    except Exception:  # noqa: BLE001 - optional metadata
        logger.warning("Could not determine the application schema version")
        return None
    if not tables:
        return None
    from app.services.checksums import sha256_of_bytes

    return f"tables:{len(tables)}:{sha256_of_bytes(','.join(tables).encode())[:12]}"


def collect_ml_metadata(backup: Backup) -> dict[str, Any]:
    """Operational metadata that Phase 5 will use as model input features.

    These are measurements only. No failure probability, uncertainty score or
    verification label is produced here — those do not exist yet.
    """
    return {
        "backup_id": backup.backup_id,
        "application_id": backup.application_id,
        "total_size_bytes": backup.total_size_bytes,
        "database_size_bytes": backup.database_size_bytes,
        "object_storage_size_bytes": backup.object_storage_size_bytes,
        "file_count": backup.file_count,
        "duration_seconds": backup.duration_seconds,
        "warning_count": backup.warning_count,
        "created_at": backup.created_at,
        "database_type": backup.database_type,
        "backup_method": backup.backup_method,
        "consistency_mode": backup.consistency_mode,
        "application_criticality": backup.application_criticality,
        "application_schema_version": backup.application_schema_version,
        "database_server_version": backup.database_server_version,
        "previous_backup_id": backup.previous_backup_id,
        "size_change_bytes": backup.size_change_bytes,
        "size_change_ratio": backup.size_change_ratio,
        "file_count_change": backup.file_count_change,
    }


# ---------------------------------------------------------------------------
# The coordinated capture workflow
# ---------------------------------------------------------------------------


def execute_backup_job(session: Session, job: Job) -> None:
    """Run one backup job end to end.

    Every failure path marks both the job and the backup FAILED, releases the
    write pause and removes the temporary working directory.
    """
    settings = get_settings()
    backup = session.get(Backup, job.backup_id) if job.backup_id else None
    if backup is None:
        jobs.finish_job(
            session, job, state=JOB_FAILED, stage=STAGE_FAILED,
            error_message="job has no associated backup record",
        )
        return

    application = session.get(Application, job.application_id)
    started_at = datetime.now(timezone.utc)
    backup.status = BACKUP_RUNNING
    backup.started_at = started_at
    session.commit()

    work_root = Path(settings.backup_work_dir)
    work_dir: Path | None = None

    def log(stage: str, message: str, severity: str = SEVERITY_INFO) -> None:
        jobs.add_log(session, job, stage=stage, message=message, severity=severity,
                     backup_id=backup.backup_id)
        jobs.heartbeat(session, job, stage=stage)

    try:
        # 1. Validate configuration ------------------------------------------
        log(STAGE_VALIDATING, "Validating the registered application configuration.")
        if application is None:
            raise BackupRequestError(f"application '{job.application_id}' is no longer registered")

        databases = get_database_registry()
        storages = get_storage_registry()
        if application.database_connection_ref not in databases:
            raise BackupRequestError(
                f"database connection reference '{application.database_connection_ref}' "
                "is not configured"
            )
        if application.storage_connection_ref not in storages:
            raise BackupRequestError(
                f"storage connection reference '{application.storage_connection_ref}' "
                "is not configured"
            )
        db_connection = databases[application.database_connection_ref]
        storage_connection = storages[application.storage_connection_ref]

        repository.ensure_repository_bucket()
        repository.assert_prefix_unused(application.application_id, backup.backup_id)

        # 2. Acquire the application lock ------------------------------------
        log(STAGE_ACQUIRING_LOCK, "Acquiring the application backup lock.")
        with application_lock(application.application_id):
            work_root.mkdir(parents=True, exist_ok=True)
            work_dir = Path(tempfile.mkdtemp(prefix=f"{backup.backup_id}-", dir=work_root))

            # 3-4. Pause writes and wait for in-flight writes to drain -------
            log(
                STAGE_PAUSING_WRITES,
                "Requesting the application to pause writes and waiting for in-flight "
                "writes to finish.",
            )
            client = coordination.build_client(application.health_check_ref)
            with coordination.paused_writes(
                client, reason=f"RecoverabilityLab backup {backup.backup_id}"
            ):
                log(STAGE_PAUSING_WRITES, "Application writes paused; capture boundary established.")

                # 5. Database archive ----------------------------------------
                log(STAGE_BACKING_UP_DATABASE, "Creating the PostgreSQL archive with pg_dump.")
                archive = create_database_archive(
                    db_connection, work_dir / repository.DATABASE_ARCHIVE_NAME
                )
                log(
                    STAGE_BACKING_UP_DATABASE,
                    f"Database archive created: {archive.size_bytes} bytes, "
                    f"sha256 {archive.sha256[:16]}…",
                )
                repository.upload_file(
                    archive.path,
                    repository.database_archive_key(application.application_id, backup.backup_id),
                    content_type="application/octet-stream",
                )
                backup.database_size_bytes = archive.size_bytes
                backup.database_sha256 = archive.sha256
                backup.database_server_version = archive.server_version
                session.commit()

                # 6. Object storage ------------------------------------------
                log(
                    STAGE_BACKING_UP_OBJECTS,
                    f"Copying objects from bucket '{application.storage_bucket}'.",
                )
                object_result = back_up_objects(
                    storage_connection,
                    application.storage_bucket,
                    application.application_id,
                    backup.backup_id,
                    work_dir=work_dir / "objects",
                )
                for warning in object_result.warnings:
                    log(STAGE_BACKING_UP_OBJECTS, warning, severity=SEVERITY_WARNING)
                log(
                    STAGE_BACKING_UP_OBJECTS,
                    f"Copied {object_result.file_count} object(s), "
                    f"{object_result.total_size_bytes} bytes.",
                )

                # 7. Manifest and checksums ----------------------------------
                log(STAGE_GENERATING_MANIFEST, "Generating the manifest and checksum documents.")
                backup.application_schema_version = read_application_schema_version(
                    application.database_connection_ref
                )
                completed_at = datetime.now(timezone.utc)
                document = manifest_service.build_manifest(
                    backup_id=backup.backup_id,
                    application_id=application.application_id,
                    application_name=application.name,
                    backup_type=backup.backup_type,
                    trigger_type=backup.trigger_type,
                    consistency_mode=backup.consistency_mode,
                    backup_method=backup.backup_method,
                    started_at=started_at,
                    completed_at=completed_at,
                    repository_bucket=backup.repository_bucket,
                    repository_prefix=backup.repository_prefix,
                    database_type=application.database_type,
                    database_archive=archive,
                    objects=object_result.objects,
                    warnings=object_result.warnings,
                    application_criticality=application.criticality,
                    application_schema_version=backup.application_schema_version,
                )
                manifest_service.validate_manifest(document)

                checksums = manifest_service.build_checksums(
                    database_archive=archive, objects=object_result.objects
                )
                repository.put_json(
                    repository.checksums_key(application.application_id, backup.backup_id),
                    checksums,
                )
                # The manifest is uploaded last: its presence is what marks the
                # package complete.
                manifest_location = repository.manifest_key(
                    application.application_id, backup.backup_id
                )
                repository.put_json(manifest_location, document)

            # Writes resume here; the lock is still held while we finalize.

            # 8. Record completion -------------------------------------------
            log(STAGE_FINALIZING, "Recording backup completion and metadata.")
            backup.object_storage_size_bytes = object_result.total_size_bytes
            backup.total_size_bytes = object_result.total_size_bytes + archive.size_bytes
            backup.file_count = object_result.file_count
            backup.warning_count = len(object_result.warnings)
            backup.manifest_location = manifest_location
            backup.completed_at = completed_at
            backup.duration_seconds = round((completed_at - started_at).total_seconds(), 3)
            apply_comparison_metadata(session, backup)
            backup.status = BACKUP_COMPLETED
            backup.verification_status = VERIFICATION_UNTESTED
            session.commit()

        log(
            STAGE_COMPLETED,
            f"Backup {backup.backup_id} completed: {backup.total_size_bytes} bytes, "
            f"{backup.file_count} object(s). Verification status remains UNTESTED.",
        )
        jobs.finish_job(session, job, state=JOB_SUCCEEDED, stage=STAGE_COMPLETED)
        logger.info(
            "Backup completed",
            extra={"context": collect_ml_metadata(backup)},
        )

    except (
        BackupRequestError,
        DatabaseBackupError,
        ObjectBackupError,
        coordination.CoordinationError,
        repository.RepositoryError,
        manifest_service.ManifestValidationError,
    ) as exc:
        _fail(session, job, backup, str(exc))
    except Exception as exc:  # noqa: BLE001 - never leave a job half-finished
        logger.exception("Unexpected backup failure")
        _fail(session, job, backup, f"unexpected {type(exc).__name__}: {exc}")
    finally:
        _cleanup_work_dir(work_dir)


def _fail(session: Session, job: Job, backup: Backup, message: str) -> None:
    session.rollback()
    backup = session.get(Backup, backup.backup_id)
    now = datetime.now(timezone.utc)
    if backup is not None:
        backup.status = BACKUP_FAILED
        backup.completed_at = now
        if backup.started_at is not None:
            backup.duration_seconds = round((now - backup.started_at).total_seconds(), 3)
        backup.error_message = message[:2000]
    job = session.get(Job, job.job_id)
    jobs.add_log(
        session,
        job,
        stage=STAGE_FAILED,
        severity=SEVERITY_ERROR,
        message=f"Backup failed: {message}",
        backup_id=backup.backup_id if backup else None,
    )
    session.commit()
    jobs.finish_job(session, job, state=JOB_FAILED, stage=STAGE_FAILED, error_message=message)
    logger.error(
        "Backup failed",
        extra={
            "context": {
                "job_id": job.job_id,
                "backup_id": backup.backup_id if backup else None,
                "error": message[:500],
            }
        },
    )


def _cleanup_work_dir(work_dir: Path | None) -> None:
    if work_dir is None:
        return
    try:
        shutil.rmtree(work_dir, ignore_errors=True)
    except OSError:
        logger.warning("Could not remove the temporary backup working directory")


# ---------------------------------------------------------------------------
# Queries
# ---------------------------------------------------------------------------


def list_backups(
    session: Session,
    *,
    application_id: str | None = None,
    status: str | None = None,
    limit: int = 200,
) -> list[Backup]:
    query = select(Backup).order_by(Backup.created_at.desc()).limit(min(limit, 500))
    if application_id:
        query = query.where(Backup.application_id == application_id)
    if status:
        query = query.where(Backup.status == status)
    return list(session.execute(query).scalars())


def get_backup(session: Session, backup_id: str) -> Backup | None:
    return session.get(Backup, backup_id)


def backup_statistics(session: Session) -> dict[str, Any]:
    """Real aggregate counts for the overview page."""
    from app.models.enums import JOB_QUEUED, JOB_RUNNING

    totals = {
        "total_backups": session.execute(select(func.count()).select_from(Backup)).scalar_one(),
        "completed_backups": session.execute(
            select(func.count()).select_from(Backup).where(Backup.status == BACKUP_COMPLETED)
        ).scalar_one(),
        "failed_backups": session.execute(
            select(func.count()).select_from(Backup).where(Backup.status == BACKUP_FAILED)
        ).scalar_one(),
        "running_backups": session.execute(
            select(func.count()).select_from(Backup).where(Backup.status == BACKUP_RUNNING)
        ).scalar_one(),
        "queued_backups": session.execute(
            select(func.count()).select_from(Backup).where(Backup.status == BACKUP_QUEUED)
        ).scalar_one(),
        "active_jobs": session.execute(
            select(func.count())
            .select_from(Job)
            .where(Job.state.in_((JOB_QUEUED, JOB_RUNNING)))
        ).scalar_one(),
    }
    totals["total_backup_size_bytes"] = (
        session.execute(
            select(func.coalesce(func.sum(Backup.total_size_bytes), 0)).where(
                Backup.status == BACKUP_COMPLETED
            )
        ).scalar_one()
        or 0
    )
    latest = session.execute(
        select(Backup)
        .where(Backup.status == BACKUP_COMPLETED)
        .order_by(Backup.completed_at.desc())
        .limit(1)
    ).scalar_one_or_none()
    totals["latest_backup_at"] = latest.completed_at if latest else None
    totals["latest_backup_id"] = latest.backup_id if latest else None
    # Nothing has been restore-tested yet; say so rather than implying otherwise.
    totals["verified_backups"] = 0
    totals["untested_backups"] = totals["completed_backups"]
    return totals


# ---------------------------------------------------------------------------
# Policies
# ---------------------------------------------------------------------------


def get_policy(session: Session, application_id: str) -> BackupPolicy | None:
    return session.execute(
        select(BackupPolicy).where(BackupPolicy.application_id == application_id)
    ).scalar_one_or_none()


def upsert_policy(session: Session, application_id: str, values: dict[str, Any]) -> BackupPolicy:
    policy = get_policy(session, application_id)
    if policy is None:
        policy = BackupPolicy(application_id=application_id, **values)
        session.add(policy)
    else:
        for field, value in values.items():
            setattr(policy, field, value)
        policy.updated_at = datetime.now(timezone.utc)
    session.commit()
    session.refresh(policy)
    logger.info(
        "Backup policy saved",
        extra={"context": {"application_id": application_id, **values}},
    )
    return policy


def policies_due(session: Session, now: datetime | None = None) -> list[BackupPolicy]:
    """Enabled policies whose interval has elapsed since the last attempt.

    A policy is skipped while the application already has a queued or running
    backup, which is what stops the scheduler from stacking duplicate jobs
    across restarts.
    """
    now = now or datetime.now(timezone.utc)
    due: list[BackupPolicy] = []
    enabled = session.execute(
        select(BackupPolicy).where(BackupPolicy.enabled.is_(True))
    ).scalars()

    for policy in enabled:
        if active_backup(session, policy.application_id) is not None:
            continue
        if jobs.has_active_job(session, policy.application_id):
            continue
        last = session.execute(
            select(Backup)
            .where(Backup.application_id == policy.application_id)
            .order_by(Backup.created_at.desc())
            .limit(1)
        ).scalar_one_or_none()
        if last is None:
            due.append(policy)
            continue
        reference = last.created_at
        if reference.tzinfo is None:
            reference = reference.replace(tzinfo=timezone.utc)
        if now - reference >= timedelta(minutes=policy.schedule_interval_minutes):
            due.append(policy)
    return due
