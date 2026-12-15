"""Feature 7: the verification pipeline.

One run walks a fixed sequence of stages. Three properties are load-bearing:

* **Every stage is bounded.** A run that hangs becomes an ERROR with a
  timeout category, never an unbounded wait and never a silent failure.
* **Cleanup always happens**, in a ``finally``, scoped to the resources this
  run generated. A cleanup failure is recorded separately and does not change
  the verdict, because failing to tidy up the lab says nothing about whether
  the backup restores.
* **Failures are classified at the point they occur.** ``VerificationFailure``
  means the backup is at fault; ``InfrastructureFailure`` means the lab is.
  Collapsing the two at the end would lose the distinction that makes a
  report trustworthy.
"""
from __future__ import annotations

import os
import shutil
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from app import integrity, object_restore, pg_restore, repository, restored_app, validation
from app.config import get_settings, restore_account
from app.results import (
    CheckRecorder,
    InfrastructureFailure,
    Stopwatch,
    VerificationFailure,
)
from app.safety import new_resource_token, recovery_bucket_name, recovery_database_name, sanitize

# Stage vocabulary, mirrored by the control plane.
STAGE_QUEUED = "VERIFICATION_QUEUED"
STAGE_VALIDATING_BACKUP = "VALIDATING_BACKUP"
STAGE_VALIDATING_MANIFEST = "VALIDATING_MANIFEST"
STAGE_PREPARING_ENVIRONMENT = "PREPARING_RECOVERY_ENVIRONMENT"
STAGE_VERIFYING_ARCHIVE = "VERIFYING_ARCHIVE"
STAGE_RESTORING_DATABASE = "RESTORING_DATABASE"
STAGE_RESTORING_OBJECTS = "RESTORING_OBJECTS"
STAGE_VALIDATING_FILE_INTEGRITY = "VALIDATING_FILE_INTEGRITY"
STAGE_VALIDATING_FILE_FORMATS = "VALIDATING_FILE_FORMATS"
STAGE_VALIDATING_DATABASE = "VALIDATING_DATABASE"
STAGE_VALIDATING_RELATIONSHIPS = "VALIDATING_APPLICATION_RELATIONSHIPS"
STAGE_TESTING_APPLICATION = "TESTING_RESTORED_APPLICATION"
STAGE_GENERATING_REPORT = "GENERATING_REPORT"
STAGE_CLEANING_UP = "CLEANING_UP"
STAGE_FINISHED = "VERIFICATION_FINISHED"

STATUS_QUEUED = "QUEUED"
STATUS_RUNNING = "RUNNING"
STATUS_PASSED = "PASSED"
STATUS_FAILED = "FAILED"
STATUS_ERROR = "ERROR"

FAILURE_INFRA_TIMEOUT = "INFRA_TIMEOUT"
FAILURE_INFRA_UNEXPECTED = "INFRA_UNEXPECTED_ERROR"
FAILURE_INFRA_RECOVERY_DATABASE = "INFRA_RECOVERY_DATABASE_UNAVAILABLE"
FAILURE_INFRA_RECOVERY_STORAGE = "INFRA_RECOVERY_STORAGE_UNAVAILABLE"


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime | None) -> str | None:
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if value else None


@dataclass
class VerificationRequest:
    verification_id: str
    backup_id: str
    application_id: str
    repository_bucket: str
    repository_prefix: str
    database_sha256: str | None = None
    file_count: int | None = None


@dataclass
class RunState:
    """Everything the control plane can observe about one run."""

    request: VerificationRequest
    status: str = STATUS_QUEUED
    stage: str = STAGE_QUEUED
    recorder: CheckRecorder = field(default_factory=CheckRecorder)
    logs: list[dict[str, str]] = field(default_factory=list)

    failure_category: str | None = None
    failure_summary: str | None = None

    backup_readable: bool | None = None
    restore_succeeded: bool | None = None
    application_recovered: bool | None = None

    rows_restored: int | None = None
    objects_restored: int | None = None
    bytes_restored: int | None = None
    database_restore_seconds: float | None = None
    object_restore_seconds: float | None = None
    validation_seconds: float | None = None
    recovery_time_seconds: float | None = None

    recovery_database_name: str | None = None
    recovery_bucket: str | None = None
    cleanup_status: str = "PENDING"
    cleanup_error: str | None = None

    queued_at: datetime = field(default_factory=_utcnow)
    started_at: datetime | None = None
    completed_at: datetime | None = None
    duration_seconds: float | None = None

    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def log(self, message: str, severity: str = "INFO") -> None:
        with self._lock:
            self.logs.append(
                {
                    "created_at": _iso(_utcnow()) or "",
                    "stage": self.stage,
                    "severity": severity,
                    "message": sanitize(message, limit=800),
                }
            )

    def set_stage(self, stage: str) -> None:
        with self._lock:
            self.stage = stage
        self.log(f"Entering stage {stage}")

    @property
    def terminal(self) -> bool:
        return self.status in (STATUS_PASSED, STATUS_FAILED, STATUS_ERROR)

    def snapshot(self) -> dict[str, Any]:
        counts = self.recorder.counts()
        return {
            "verification_id": self.request.verification_id,
            "backup_id": self.request.backup_id,
            "application_id": self.request.application_id,
            "status": self.status,
            "stage": self.stage,
            "failure_category": self.failure_category,
            "failure_summary": self.failure_summary,
            "backup_readable": self.backup_readable,
            "restore_succeeded": self.restore_succeeded,
            "application_recovered": self.application_recovered,
            "checks_total": counts["total"],
            "checks_passed": counts["passed"],
            "checks_failed": counts["failed"],
            "checks_errored": counts["errored"],
            "checks_skipped": counts["skipped"],
            "checks": self.recorder.to_list(),
            "logs": list(self.logs),
            "rows_restored": self.rows_restored,
            "objects_restored": self.objects_restored,
            "bytes_restored": self.bytes_restored,
            "database_restore_seconds": self.database_restore_seconds,
            "object_restore_seconds": self.object_restore_seconds,
            "validation_seconds": self.validation_seconds,
            "recovery_time_seconds": self.recovery_time_seconds,
            "recovery_database_name": self.recovery_database_name,
            "recovery_bucket": self.recovery_bucket,
            "cleanup_status": self.cleanup_status,
            "cleanup_error": self.cleanup_error,
            "queued_at": _iso(self.queued_at),
            "started_at": _iso(self.started_at),
            "completed_at": _iso(self.completed_at),
            "duration_seconds": self.duration_seconds,
        }


class Deadline:
    """A wall-clock budget for one run."""

    def __init__(self, seconds: float) -> None:
        self._expires_at = time.monotonic() + seconds
        self._budget = seconds

    def check(self, stage: str) -> None:
        if time.monotonic() > self._expires_at:
            raise InfrastructureFailure(
                FAILURE_INFRA_TIMEOUT,
                f"Verification exceeded its {self._budget:.0f}s budget during {stage}.",
            )

    @property
    def remaining(self) -> float:
        return max(0.0, self._expires_at - time.monotonic())


def execute(state: RunState) -> None:
    """Run the pipeline to completion. Never raises."""
    settings = get_settings()
    state.status = STATUS_RUNNING
    state.started_at = _utcnow()
    overall = Stopwatch()
    deadline = Deadline(settings.verification_timeout_seconds)

    token = new_resource_token()
    work_dir = os.path.join(settings.verifier_work_dir, state.request.verification_id)

    try:
        _run_pipeline_body(
            state=state,
            settings=settings,
            deadline=deadline,
            token=token,
            work_dir=work_dir,
        )
    except VerificationFailure as exc:
        state.status = STATUS_FAILED
        state.failure_category = exc.category
        state.failure_summary = exc.summary
        state.log(f"Verification failed: {exc.summary}", severity="ERROR")
    except InfrastructureFailure as exc:
        state.status = STATUS_ERROR
        state.failure_category = exc.category
        state.failure_summary = exc.summary
        state.log(
            f"Verification could not complete because of the lab, not the backup: "
            f"{exc.summary}",
            severity="ERROR",
        )
    except Exception as exc:  # noqa: BLE001 - never let a run hang unexplained
        state.status = STATUS_ERROR
        state.failure_category = FAILURE_INFRA_UNEXPECTED
        state.failure_summary = sanitize(
            f"Unexpected error in the verification worker: {exc!r}", limit=600
        )
        state.log(state.failure_summary, severity="ERROR")
    finally:
        state.duration_seconds = overall.elapsed()
        state.completed_at = _utcnow()
        state.stage = STAGE_FINISHED
        if state.status == STATUS_RUNNING:
            state.status = STATUS_ERROR
            state.failure_category = FAILURE_INFRA_UNEXPECTED
            state.failure_summary = "The run ended without reaching a verdict."
        state.log(f"Verification finished with status {state.status}")


def _run_pipeline_body(*, state, settings, deadline, token, work_dir) -> None:
    """The stages themselves, with resource cleanup bound to this frame."""
    request = state.request
    recorder = state.recorder
    source_client = repository.build_repository_client()
    recovery_client = object_restore.build_recovery_client()

    database_name: str | None = None
    recovery_bucket: str | None = None
    app_handle: restored_app.RestoredAppProcess | None = None
    connection = None

    try:
        # --- Stage: validate eligibility and reach the repository ---------
        state.set_stage(STAGE_VALIDATING_BACKUP)
        deadline.check(STAGE_VALIDATING_BACKUP)
        _check_research_fault(request.repository_prefix)
        _check_environment_ready(recorder)

        # --- Stage: manifest and package integrity ------------------------
        state.set_stage(STAGE_VALIDATING_MANIFEST)
        deadline.check(STAGE_VALIDATING_MANIFEST)
        package = integrity.load_and_validate(
            client=source_client,
            bucket=request.repository_bucket,
            prefix=request.repository_prefix,
            expected_backup_id=request.backup_id,
            expected_application_id=request.application_id,
            recorded_database_sha256=request.database_sha256,
            recorded_file_count=request.file_count,
            recorder=recorder,
        )
        state.log(
            f"Manifest describes {package.object_count} objects and a "
            f"{package.database_size_bytes} byte database archive."
        )

        # --- Stage: prepare the isolated environment ----------------------
        state.set_stage(STAGE_PREPARING_ENVIRONMENT)
        deadline.check(STAGE_PREPARING_ENVIRONMENT)
        os.makedirs(work_dir, exist_ok=True)
        database_name = recovery_database_name(token)
        recovery_bucket = recovery_bucket_name(token)
        state.recovery_database_name = database_name
        state.recovery_bucket = recovery_bucket
        pg_restore.create_recovery_database(database_name)
        object_restore.create_recovery_bucket(recovery_client, recovery_bucket)
        state.log("Isolated recovery database and bucket created for this run.")

        # --- Stage: recompute the archive digest --------------------------
        state.set_stage(STAGE_VERIFYING_ARCHIVE)
        deadline.check(STAGE_VERIFYING_ARCHIVE)
        integrity.verify_archive_digest(
            client=source_client, package=package, recorder=recorder
        )
        # Everything up to here read the package successfully.
        state.backup_readable = True

        # --- Stage: restore the database ----------------------------------
        state.set_stage(STAGE_RESTORING_DATABASE)
        deadline.check(STAGE_RESTORING_DATABASE)
        timer = Stopwatch()
        archive_path = os.path.join(work_dir, "database.dump")
        with open(archive_path, "wb") as fh:
            repository.download_to_file(
                source_client,
                package.bucket,
                package.database_key,
                fh,
                settings.transfer_chunk_bytes,
            )
        outcome = pg_restore.restore_archive(
            archive_path=archive_path, database_name=database_name
        )
        state.database_restore_seconds = timer.elapsed()
        recorder.passed(
            "DATABASE_RESTORE",
            1,
            "Database archive restores without error",
            expected="pg_restore exits 0 with --exit-on-error",
            actual=f"exit code {outcome.exit_code}, {len(outcome.warnings)} warnings",
            detail=sanitize("; ".join(outcome.warnings[:10])) or None,
            duration_seconds=state.database_restore_seconds,
        )
        try:
            os.unlink(archive_path)
        except OSError:
            pass

        # --- Stage: restore the objects -----------------------------------
        state.set_stage(STAGE_RESTORING_OBJECTS)
        deadline.check(STAGE_RESTORING_OBJECTS)
        timer = Stopwatch()
        restore_result = object_restore.restore_objects(
            source_client=source_client,
            recovery_client=recovery_client,
            repository_bucket=package.bucket,
            objects=package.objects,
            recovery_bucket=recovery_bucket,
            work_dir=work_dir,
        )
        state.object_restore_seconds = timer.elapsed()
        state.objects_restored = restore_result.count
        state.bytes_restored = restore_result.bytes_restored

        # --- Stage: per-object integrity ----------------------------------
        state.set_stage(STAGE_VALIDATING_FILE_INTEGRITY)
        args = {
            "expected": f"{package.object_count} objects restored with matching digests",
            "actual": f"{restore_result.count} restored, {len(restore_result.problems)} problems",
            "items_checked": package.object_count,
            "items_failed": len(restore_result.problems),
            "duration_seconds": state.object_restore_seconds,
        }
        if restore_result.problems:
            recorder.failed(
                "OBJECT_RESTORE",
                1,
                "Every backed-up object restores and verifies",
                detail=sanitize(object_restore.summarise_problems(restore_result)),
                **args,
            )
        else:
            recorder.passed(
                "OBJECT_RESTORE", 1, "Every backed-up object restores and verifies", **args
            )
        object_restore.raise_if_unrecoverable(restore_result, package.object_count)

        # Both halves of the package are now back. Restoration succeeded even
        # if later application-level validation finds the data unusable --
        # that distinction is the point of reporting these separately.
        state.restore_succeeded = True

        # --- Stage: file formats (level 2) --------------------------------
        state.set_stage(STAGE_VALIDATING_FILE_FORMATS)
        deadline.check(STAGE_VALIDATING_FILE_FORMATS)
        validation_timer = Stopwatch()
        validation.validate_file_formats(
            recovery_client=recovery_client,
            bucket=recovery_bucket,
            restored_objects=restore_result.restored,
            recorder=recorder,
        )

        # --- Stage: database validation (level 3) -------------------------
        state.set_stage(STAGE_VALIDATING_DATABASE)
        deadline.check(STAGE_VALIDATING_DATABASE)
        connection = pg_restore.connect(restore_account(), database_name)
        connection.set_session(readonly=True, autocommit=True)
        snapshot = validation.validate_database(connection=connection, recorder=recorder)
        state.rows_restored = snapshot.total_rows

        # --- Stage: cross-service consistency (level 4) -------------------
        state.set_stage(STAGE_VALIDATING_RELATIONSHIPS)
        deadline.check(STAGE_VALIDATING_RELATIONSHIPS)
        validation.validate_cross_service_consistency(
            snapshot=snapshot,
            restored_keys=restore_result.keys(),
            restored_sizes=restore_result.sizes(),
            recorder=recorder,
        )
        state.validation_seconds = validation_timer.elapsed()

        # --- Stage: the restored application (level 5) --------------------
        state.set_stage(STAGE_TESTING_APPLICATION)
        deadline.check(STAGE_TESTING_APPLICATION)
        if recorder.has_failures():
            # Launching the application on data already known to be broken
            # would prove nothing, and its startup failure would look like a
            # lab problem rather than the backup problem already found.
            recorder.skipped(
                "APPLICATION_API",
                5,
                "Restored application functionality",
                expected="the application runs against the restored data",
                actual="skipped",
                detail=(
                    "Earlier validation levels already failed, so the restored data "
                    "is known to be unusable. Running the application here would add "
                    "no evidence and could misattribute the failure."
                ),
            )
            state.application_recovered = False
        else:
            pg_restore.grant_application_read_access(database_name)
            app_handle = restored_app.launch(
                database_name=database_name, recovery_bucket=recovery_bucket
            )
            state.application_recovered = restored_app.exercise_api(
                handle=app_handle,
                expected_invoice_numbers=set(snapshot.invoice_file_keys),
                recorder=recorder,
            )
            # Measured from the start of the run to a working application:
            # the observed recovery time, not the configured RTO target.
            state.recovery_time_seconds = round(
                (_utcnow() - (state.started_at or _utcnow())).total_seconds(), 3
            )

        # --- Stage: verdict ------------------------------------------------
        state.set_stage(STAGE_GENERATING_REPORT)
        if recorder.has_failures():
            failed = [c for c in recorder.checks if c.status == "FAILED"]
            raise VerificationFailure(
                _category_for(failed[0].check_type),
                f"{len(failed)} validation checks failed, beginning with: {failed[0].name}.",
            )
        state.status = STATUS_PASSED
        state.log("All validation levels passed. This backup is demonstrably recoverable.")

    finally:
        state.set_stage(STAGE_CLEANING_UP)
        _cleanup(
            state=state,
            recovery_client=recovery_client,
            database_name=database_name,
            recovery_bucket=recovery_bucket,
            app_handle=app_handle,
            connection=connection,
            work_dir=work_dir,
        )


def _check_research_fault(repository_prefix: str) -> None:
    """Induce a recovery-environment error for research fixtures.

    Disabled unless ``research_fault_prefix`` is configured, which it is not
    in any normal deployment. When it is, a package under that prefix fails
    as an infrastructure problem -- which is the whole point: the run must
    end as ERROR, the backup must end INCONCLUSIVE rather than
    VERIFICATION_FAILED, and the dataset must exclude the row. Those three
    behaviours are only demonstrated by an error that actually happens.
    """
    prefix = get_settings().research_fault_prefix.strip()
    if not prefix:
        return
    if not repository_prefix.startswith(prefix):
        return
    raise InfrastructureFailure(
        FAILURE_INFRA_RECOVERY_DATABASE,
        "A research-configured recovery environment fault was induced for this "
        "package. The verification lab failed; this says nothing about whether "
        "the backup is recoverable.",
    )


def _check_environment_ready(recorder: CheckRecorder) -> None:
    """Confirm the lab is usable before blaming a backup for anything."""
    timer = Stopwatch()
    if not pg_restore.recovery_database_reachable():
        recorder.errored(
            "INTEGRITY",
            1,
            "Isolated recovery environment is available",
            expected="recovery PostgreSQL accepts connections",
            actual="unreachable",
            duration_seconds=timer.elapsed(),
        )
        raise InfrastructureFailure(
            FAILURE_INFRA_RECOVERY_DATABASE,
            "The isolated recovery database is unavailable, so this backup could not "
            "be tested. This is not a finding about the backup.",
        )
    if not object_restore.recovery_storage_reachable():
        recorder.errored(
            "INTEGRITY",
            1,
            "Isolated recovery environment is available",
            expected="recovery object storage accepts requests",
            actual="unreachable",
            duration_seconds=timer.elapsed(),
        )
        raise InfrastructureFailure(
            FAILURE_INFRA_RECOVERY_STORAGE,
            "Isolated recovery object storage is unavailable, so this backup could not "
            "be tested. This is not a finding about the backup.",
        )
    recorder.passed(
        "INTEGRITY",
        1,
        "Isolated recovery environment is available",
        expected="recovery database and recovery storage both reachable",
        actual="both reachable",
        duration_seconds=timer.elapsed(),
    )


def _category_for(check_type: str) -> str:
    return {
        "INTEGRITY": "CHECKSUM_MISMATCH",
        "FILE_FORMAT": "FILE_FORMAT_INVALID",
        "DATABASE_RESTORE": "DATABASE_RESTORE_FAILED",
        "OBJECT_RESTORE": "OBJECT_RESTORE_FAILED",
        "DATABASE": "DATABASE_VALIDATION_FAILED",
        "APPLICATION_CONSISTENCY": "MISSING_REFERENCED_OBJECT",
        "APPLICATION_API": "APPLICATION_API_FAILED",
    }.get(check_type, "APPLICATION_CONSISTENCY_FAILED")


def _cleanup(
    *, state, recovery_client, database_name, recovery_bucket, app_handle, connection, work_dir
) -> None:
    """Remove exactly what this run created, and nothing else.

    Scope is enforced three ways: the database and bucket names were
    generated by this run and are pattern-checked before use, the working
    directory is named after the verification id, and the recovery
    credentials cannot reach production at all.
    """
    problems: list[str] = []

    if app_handle is not None:
        try:
            app_handle.terminate()
        except Exception as exc:  # noqa: BLE001
            problems.append(f"restored application: {sanitize(exc, limit=200)}")
            restored_app.stop_orphaned_process(getattr(app_handle, "process", None))

    if connection is not None:
        try:
            connection.close()
        except Exception:  # noqa: BLE001 - a closed connection is not a finding
            pass

    if recovery_bucket and recovery_client is not None:
        try:
            removed = object_restore.delete_recovery_bucket(recovery_client, recovery_bucket)
            state.log(f"Removed {removed} restored objects and the run's recovery bucket.")
        except Exception as exc:  # noqa: BLE001
            problems.append(f"recovery bucket: {sanitize(exc, limit=200)}")

    if database_name:
        try:
            pg_restore.drop_recovery_database(database_name)
            state.log("Dropped this run's isolated recovery database.")
        except Exception as exc:  # noqa: BLE001
            problems.append(f"recovery database: {sanitize(exc, limit=200)}")

    if work_dir and os.path.isdir(work_dir):
        try:
            shutil.rmtree(work_dir)
        except OSError as exc:
            problems.append(f"working directory: {sanitize(exc, limit=200)}")

    if problems:
        # Recorded, but never allowed to change the verdict: a verified
        # backup stays verified even if the lab needs manual tidying.
        state.cleanup_status = "PARTIAL" if len(problems) < 3 else "FAILED"
        state.cleanup_error = sanitize("; ".join(problems))
        state.log(f"Cleanup did not fully succeed: {state.cleanup_error}", severity="WARNING")
    else:
        state.cleanup_status = "COMPLETED"
