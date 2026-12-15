"""Backup, policy and job endpoints."""
from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.models import Application
from app.models.enums import BACKUP_STATUSES, JOB_STATES
from app.schemas.backup import (
    BackupAccepted,
    BackupCreateRequest,
    BackupListItem,
    BackupOut,
    BackupPolicyOut,
    BackupPolicyUpdate,
    BackupStatisticsOut,
    JobDetailOut,
    JobLogOut,
    JobOut,
    ManifestOut,
)
from app.services import backups as backup_service
from app.services import jobs as job_service
from app.services import repository

logger = logging.getLogger("control_plane.api.backups")

# Endpoints hung off an application: /applications/{id}/backups, /backup-policy
application_router = APIRouter(prefix="/applications", tags=["backups"])
# Endpoints for the backup inventory itself: /backups...
backup_router = APIRouter(prefix="/backups", tags=["backups"])
# Job monitoring: /jobs...
job_router = APIRouter(prefix="/jobs", tags=["jobs"])


def _require_application(db: Session, application_id: str) -> Application:
    application = db.get(Application, application_id)
    if application is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Application '{application_id}' is not registered",
        )
    return application


def _require_backup(db: Session, backup_id: str):
    backup = backup_service.get_backup(db, backup_id)
    if backup is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=f"Backup '{backup_id}' does not exist"
        )
    return backup


# ---------------------------------------------------------------------------
# Backup creation and inventory
# ---------------------------------------------------------------------------


@application_router.post(
    "/{application_id}/backups",
    response_model=BackupAccepted,
    status_code=status.HTTP_202_ACCEPTED,
)
def create_backup(
    application_id: str,
    payload: BackupCreateRequest | None = None,
    db: Session = Depends(get_db),
) -> BackupAccepted:
    """Queue a backup and return immediately with its identifiers.

    The capture itself runs in the background worker, so this request never
    blocks on pg_dump or object transfers.
    """
    application = _require_application(db, application_id)
    try:
        backup, job = backup_service.request_backup(db, application, trigger_type="MANUAL")
    except backup_service.BackupConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except backup_service.BackupRequestError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc

    return BackupAccepted(
        backup_id=backup.backup_id,
        job_id=job.job_id,
        application_id=application.application_id,
        status=backup.status,
        trigger_type=backup.trigger_type,
        message=(
            f"Backup {backup.backup_id} accepted. Poll /api/v1/jobs/{job.job_id} for progress."
        ),
    )


@backup_router.get("", response_model=list[BackupListItem])
def list_backups(
    application_id: str | None = Query(None),
    backup_status: str | None = Query(None, alias="status"),
    limit: int = Query(200, ge=1, le=500),
    db: Session = Depends(get_db),
) -> list[BackupListItem]:
    if backup_status is not None and backup_status not in BACKUP_STATUSES:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"status must be one of {list(BACKUP_STATUSES)}",
        )
    records = backup_service.list_backups(
        db, application_id=application_id, status=backup_status, limit=limit
    )
    names = {
        application.application_id: application.name
        for application in db.execute(select(Application)).scalars()
    }
    return [
        BackupListItem(
            **BackupOut.model_validate(record).model_dump(),
            application_name=names.get(record.application_id),
        )
        for record in records
    ]


@backup_router.get("/statistics", response_model=BackupStatisticsOut)
def backup_statistics(db: Session = Depends(get_db)) -> BackupStatisticsOut:
    return BackupStatisticsOut(**backup_service.backup_statistics(db))


@backup_router.get("/{backup_id}", response_model=BackupOut)
def get_backup(backup_id: str, db: Session = Depends(get_db)) -> BackupOut:
    return BackupOut.model_validate(_require_backup(db, backup_id))


@backup_router.get("/{backup_id}/manifest", response_model=ManifestOut)
def get_manifest(backup_id: str, db: Session = Depends(get_db)) -> ManifestOut:
    """Read the stored manifest (and checksums) from the repository."""
    backup = _require_backup(db, backup_id)
    if not backup.manifest_location:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=(
                f"Backup '{backup_id}' has no manifest; its status is {backup.status} "
                "and the package is not a complete recovery point."
            ),
        )
    try:
        document = repository.get_json(backup.manifest_location)
    except FileNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="The manifest is recorded but missing from the backup repository",
        ) from exc
    except repository.RepositoryError as exc:
        logger.error(
            "Manifest read failed",
            extra={"context": {"backup_id": backup_id, "error": str(exc)[:200]}},
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="The backup repository is unavailable",
        ) from exc

    checksums = None
    try:
        checksums = repository.get_json(
            repository.checksums_key(backup.application_id, backup.backup_id)
        )
    except (FileNotFoundError, repository.RepositoryError):
        logger.warning(
            "Checksums document unavailable", extra={"context": {"backup_id": backup_id}}
        )

    return ManifestOut(
        backup_id=backup.backup_id,
        manifest_location=backup.manifest_location,
        manifest=document,
        checksums=checksums,
    )


@backup_router.get("/{backup_id}/logs", response_model=list[JobLogOut])
def get_backup_logs(backup_id: str, db: Session = Depends(get_db)) -> list[JobLogOut]:
    _require_backup(db, backup_id)
    return [JobLogOut.model_validate(entry) for entry in job_service.get_logs_for_backup(db, backup_id)]


# ---------------------------------------------------------------------------
# Backup policies
# ---------------------------------------------------------------------------


@application_router.get("/{application_id}/backup-policy", response_model=BackupPolicyOut)
def get_backup_policy(application_id: str, db: Session = Depends(get_db)) -> BackupPolicyOut:
    """Return the stored policy, or the defaults when none has been saved."""
    _require_application(db, application_id)
    policy = backup_service.get_policy(db, application_id)
    if policy is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=(
                f"No backup policy is configured for '{application_id}'. "
                "Use PUT to create one."
            ),
        )
    return BackupPolicyOut.model_validate(policy)


@application_router.put("/{application_id}/backup-policy", response_model=BackupPolicyOut)
def put_backup_policy(
    application_id: str, payload: BackupPolicyUpdate, db: Session = Depends(get_db)
) -> BackupPolicyOut:
    _require_application(db, application_id)
    policy = backup_service.upsert_policy(db, application_id, payload.model_dump())
    return BackupPolicyOut.model_validate(policy)


# ---------------------------------------------------------------------------
# Jobs
# ---------------------------------------------------------------------------


@job_router.get("", response_model=list[JobOut])
def list_jobs(
    application_id: str | None = Query(None),
    state: str | None = Query(None),
    limit: int = Query(100, ge=1, le=500),
    db: Session = Depends(get_db),
) -> list[JobOut]:
    if state is not None and state not in JOB_STATES:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"state must be one of {list(JOB_STATES)}",
        )
    return [
        JobOut.model_validate(job)
        for job in job_service.list_jobs(
            db, application_id=application_id, state=state, limit=limit
        )
    ]


@job_router.get("/{job_id}", response_model=JobDetailOut)
def get_job(job_id: str, db: Session = Depends(get_db)) -> JobDetailOut:
    job = job_service.get_job(db, job_id)
    if job is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=f"Job '{job_id}' does not exist"
        )
    return JobDetailOut(
        **JobOut.model_validate(job).model_dump(),
        logs=[JobLogOut.model_validate(entry) for entry in job_service.get_job_logs(db, job_id)],
    )


@job_router.get("/{job_id}/logs", response_model=list[JobLogOut])
def get_job_logs(job_id: str, db: Session = Depends(get_db)) -> list[JobLogOut]:
    if job_service.get_job(db, job_id) is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=f"Job '{job_id}' does not exist"
        )
    return [JobLogOut.model_validate(entry) for entry in job_service.get_job_logs(db, job_id)]
