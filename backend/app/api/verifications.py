"""Recovery verification endpoints.

The reporting here is deliberately pedantic about one thing: a result that is
not PASSED is not automatically evidence against the backup. ERROR and
INTERRUPTED mean the lab failed or the answer is unknown, and the report says
so in words rather than leaving a reader to interpret a status code.
"""
from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.models import Application, VerificationRun
from app.models.enums import (
    INFRASTRUCTURE_FAILURE_CATEGORIES,
    VERIFICATION_ERROR,
    VERIFICATION_FAILED,
    VERIFICATION_INTERRUPTED,
    VERIFICATION_PASSED,
    VERIFICATION_RUN_STATUSES,
)
from app.schemas.verification import (
    LevelSummary,
    RecoveryEnvironmentOut,
    VerificationAccepted,
    VerificationCheckOut,
    VerificationCreateRequest,
    VerificationReportOut,
    VerificationRunListItem,
    VerificationRunOut,
    VerificationStatisticsOut,
)
from app.services import backups as backup_service
from app.services import verification as verification_service
from app.services import verifier_client

logger = logging.getLogger("control_plane.api.verifications")

# Hung off a backup: /backups/{id}/verify, /backups/{id}/verifications
backup_verification_router = APIRouter(prefix="/backups", tags=["verification"])
# The verification inventory itself.
verification_router = APIRouter(prefix="/verifications", tags=["verification"])

LEVEL_NAMES = {
    1: "Backup and restore integrity",
    2: "File format validity",
    3: "Database structure and content",
    4: "Cross-service application consistency",
    5: "Restored application functionality",
}


def _require_backup(db: Session, backup_id: str):
    backup = backup_service.get_backup(db, backup_id)
    if backup is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Backup '{backup_id}' does not exist",
        )
    return backup


def _require_run(db: Session, verification_id: str) -> VerificationRun:
    run = verification_service.get_run(db, verification_id)
    if run is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Verification '{verification_id}' does not exist",
        )
    return run


# ---------------------------------------------------------------------------
# Requesting a verification
# ---------------------------------------------------------------------------


@backup_verification_router.post(
    "/{backup_id}/verify",
    response_model=VerificationAccepted,
    status_code=status.HTTP_202_ACCEPTED,
)
def verify_backup(
    backup_id: str,
    payload: VerificationCreateRequest | None = None,
    db: Session = Depends(get_db),
) -> VerificationAccepted:
    """Queue a recovery verification and return immediately.

    The restore itself runs in the isolated environment through the
    verification worker, so this request never blocks on pg_restore.
    """
    backup = _require_backup(db, backup_id)
    trigger = (payload.trigger_type if payload else None) or "MANUAL"
    try:
        run, job = verification_service.request_verification(
            db, backup, trigger_type=trigger
        )
    except verification_service.BackupNotEligibleError as exc:
        # 422 rather than 409: the request is well-formed, but this backup is
        # not a thing that can be verified.
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc
    except verification_service.VerificationConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except verification_service.VerificationRequestError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        ) from exc

    return VerificationAccepted(
        verification_id=run.verification_id,
        backup_id=run.backup_id,
        job_id=job.job_id,
        status=run.status,
    )


@backup_verification_router.get(
    "/{backup_id}/verifications", response_model=list[VerificationRunOut]
)
def list_backup_verifications(
    backup_id: str, db: Session = Depends(get_db)
) -> list[VerificationRun]:
    """Full verification history for one backup, newest first.

    History is kept rather than overwritten: a backup that verified last week
    and fails today is precisely the signal worth seeing.
    """
    _require_backup(db, backup_id)
    return verification_service.list_runs(db, backup_id=backup_id, limit=200)


# ---------------------------------------------------------------------------
# The verification inventory
# ---------------------------------------------------------------------------


@verification_router.get("", response_model=list[VerificationRunListItem])
def list_verifications(
    db: Session = Depends(get_db),
    application_id: str | None = Query(default=None),
    run_status: str | None = Query(default=None, alias="status"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> list[VerificationRunListItem]:
    if run_status is not None and run_status not in VERIFICATION_RUN_STATUSES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"status must be one of {list(VERIFICATION_RUN_STATUSES)}",
        )
    runs = verification_service.list_runs(
        db,
        application_id=application_id,
        status=run_status,
        limit=limit,
        offset=offset,
    )
    names = {
        app.application_id: app.name
        for app in db.query(Application).all()  # small table; one query beats N
    }
    items: list[VerificationRunListItem] = []
    for run in runs:
        item = VerificationRunListItem.model_validate(run)
        item.application_name = names.get(run.application_id)
        items.append(item)
    return items


@verification_router.get("/statistics", response_model=VerificationStatisticsOut)
def verification_statistics(db: Session = Depends(get_db)) -> VerificationStatisticsOut:
    return VerificationStatisticsOut(**verification_service.statistics(db))


@verification_router.get("/environment", response_model=RecoveryEnvironmentOut)
def recovery_environment() -> RecoveryEnvironmentOut:
    """Live readiness of the isolated recovery environment.

    Checked before a user queues work, so an unavailable lab is reported as
    an unavailable lab instead of being discovered mid-run.
    """
    try:
        payload = verifier_client.readiness()
    except verifier_client.VerifierUnavailableError as exc:
        return RecoveryEnvironmentOut(
            available=False,
            detail=(
                f"{exc}. Backups cannot be verified until the recovery environment "
                "is running; this says nothing about the backups themselves."
            ),
        )
    ready = bool(payload.get("ready"))
    return RecoveryEnvironmentOut(
        available=ready,
        detail=(
            "The isolated recovery environment is ready."
            if ready
            else "The isolated recovery environment is not ready."
        ),
        recovery_database=payload.get("recovery_database"),
        recovery_storage=payload.get("recovery_storage"),
        active_runs=payload.get("active_runs"),
        capacity_available=payload.get("capacity_available"),
    )


@verification_router.get("/{verification_id}", response_model=VerificationRunOut)
def get_verification(verification_id: str, db: Session = Depends(get_db)) -> VerificationRun:
    return _require_run(db, verification_id)


@verification_router.get(
    "/{verification_id}/checks", response_model=list[VerificationCheckOut]
)
def get_verification_checks(verification_id: str, db: Session = Depends(get_db)):
    _require_run(db, verification_id)
    return verification_service.get_checks(db, verification_id)


@verification_router.get("/{verification_id}/report", response_model=VerificationReportOut)
def get_verification_report(
    verification_id: str, db: Session = Depends(get_db)
) -> VerificationReportOut:
    """The evidence-based report for one run."""
    run = _require_run(db, verification_id)
    checks = verification_service.get_checks(db, verification_id)
    backup = backup_service.get_backup(db, run.backup_id)
    application = db.get(Application, run.application_id)

    check_models = [VerificationCheckOut.model_validate(c) for c in checks]
    failed = [c for c in check_models if c.status in ("FAILED", "ERROR")]

    return VerificationReportOut(
        run=VerificationRunOut.model_validate(run),
        application_name=application.name if application else None,
        backup_created_at=backup.created_at if backup else None,
        verdict=run.status,
        verdict_explanation=_explain(run),
        infrastructure_failure=run.failure_category in INFRASTRUCTURE_FAILURE_CATEGORIES,
        levels=_summarise_levels(check_models),
        checks=check_models,
        failed_checks=failed,
    )


def _summarise_levels(checks: list[VerificationCheckOut]) -> list[LevelSummary]:
    summaries: list[LevelSummary] = []
    for level in sorted(LEVEL_NAMES):
        at_level = [c for c in checks if c.level == level]
        if not at_level:
            continue
        failed = sum(1 for c in at_level if c.status == "FAILED")
        errored = sum(1 for c in at_level if c.status == "ERROR")
        passed = sum(1 for c in at_level if c.status == "PASSED")
        if failed:
            level_status = "FAILED"
        elif errored:
            level_status = "ERROR"
        elif passed:
            level_status = "PASSED"
        else:
            level_status = "SKIPPED"
        summaries.append(
            LevelSummary(
                level=level,
                name=LEVEL_NAMES[level],
                status=level_status,
                checks_total=len(at_level),
                checks_passed=passed,
                checks_failed=failed,
            )
        )
    return summaries


def _explain(run: VerificationRun) -> str:
    """State plainly what the verdict does and does not claim."""
    if run.status == VERIFICATION_PASSED:
        return (
            f"Backup {run.backup_id} was restored into an isolated environment and "
            f"passed all {run.checks_passed} checks, including application-level "
            "recovery. It is demonstrably recoverable as of this run."
        )
    if run.status == VERIFICATION_FAILED:
        return (
            f"Backup {run.backup_id} did not survive recovery testing: "
            f"{run.checks_failed} checks failed. "
            f"{run.failure_summary or ''} This is a finding about the backup."
        ).strip()
    if run.status == VERIFICATION_ERROR:
        return (
            "The verification environment failed, so this backup was not tested. "
            f"{run.failure_summary or ''} This is not evidence that the backup is "
            "unrecoverable; it is evidence that recoverability is still unknown."
        ).strip()
    if run.status == VERIFICATION_INTERRUPTED:
        return (
            "The control plane restarted while this verification was running, so its "
            "outcome is unknown. The backup has not been proven either way."
        )
    return "This verification has not finished yet."
