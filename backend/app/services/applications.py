"""Application registration service for the control plane."""
from __future__ import annotations

import logging
from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import (
    get_allowed_health_check_urls,
    get_database_registry,
    get_storage_registry,
    resolve_health_check_url,
)
from app.models import Application
from app.schemas.application import (
    ApplicationCreate,
    ApplicationOut,
    ApplicationUpdate,
    CheckResult,
    ConnectionSummary,
    ConnectionTestResult,
)
from app.services import probes

logger = logging.getLogger("control_plane.applications")


class ValidationError(ValueError):
    """Raised for rejected registration input."""


class DuplicateApplicationError(ValueError):
    """Raised when an application id is already registered."""


class ApplicationInUseError(ValueError):
    """Raised when an application still owns backup records."""


def validate_references(
    *,
    database_connection_ref: str,
    storage_connection_ref: str,
    storage_bucket: str,
    health_check_ref: str,
) -> None:
    databases = get_database_registry()
    storages = get_storage_registry()

    if database_connection_ref not in databases:
        raise ValidationError(
            f"Unknown database_connection_ref. Configured references: {sorted(databases)}"
        )
    if storage_connection_ref not in storages:
        raise ValidationError(
            f"Unknown storage_connection_ref. Configured references: {sorted(storages)}"
        )

    allowed_bucket = storages[storage_connection_ref].default_bucket
    if storage_bucket != allowed_bucket:
        raise ValidationError(
            f"storage_bucket must be '{allowed_bucket}' for connection "
            f"'{storage_connection_ref}' in this development environment"
        )

    try:
        resolve_health_check_url(health_check_ref)
    except ValueError as exc:
        raise ValidationError(str(exc)) from exc


def to_out(application: Application) -> ApplicationOut:
    """Serialize an application, enriching it with non-secret connection info."""
    databases = get_database_registry()
    storages = get_storage_registry()

    db_conn = databases.get(application.database_connection_ref)
    storage_conn = storages.get(application.storage_connection_ref)

    try:
        health_url = resolve_health_check_url(application.health_check_ref)
    except ValueError:
        health_url = None

    return ApplicationOut(
        application_id=application.application_id,
        name=application.name,
        description=application.description,
        environment=application.environment,
        criticality=application.criticality,
        database_type=application.database_type,
        database_connection_ref=application.database_connection_ref,
        storage_type=application.storage_type,
        storage_connection_ref=application.storage_connection_ref,
        storage_bucket=application.storage_bucket,
        health_check_ref=application.health_check_ref,
        created_at=application.created_at,
        updated_at=application.updated_at,
        database_connection=ConnectionSummary(**db_conn.public_summary()) if db_conn else None,
        storage_connection=ConnectionSummary(**storage_conn.public_summary()) if storage_conn else None,
        health_check_url=health_url,
    )


def list_applications(session: Session) -> list[Application]:
    return list(session.execute(select(Application).order_by(Application.created_at)).scalars())


def count_applications(session: Session) -> int:
    return session.execute(select(func.count()).select_from(Application)).scalar_one()


def get_application(session: Session, application_id: str) -> Application | None:
    return session.get(Application, application_id)


def create_application(session: Session, payload: ApplicationCreate) -> Application:
    if session.get(Application, payload.application_id) is not None:
        raise DuplicateApplicationError(
            f"Application '{payload.application_id}' is already registered"
        )
    validate_references(
        database_connection_ref=payload.database_connection_ref,
        storage_connection_ref=payload.storage_connection_ref,
        storage_bucket=payload.storage_bucket,
        health_check_ref=payload.health_check_ref,
    )

    application = Application(
        application_id=payload.application_id,
        name=payload.name,
        description=payload.description,
        environment=payload.environment,
        criticality=payload.criticality,
        database_type=payload.database_type,
        database_connection_ref=payload.database_connection_ref,
        storage_type=payload.storage_type,
        storage_connection_ref=payload.storage_connection_ref,
        storage_bucket=payload.storage_bucket,
        health_check_ref=payload.health_check_ref,
    )
    session.add(application)
    session.commit()
    session.refresh(application)

    logger.info(
        "Application registered",
        extra={
            "context": {
                "application_id": application.application_id,
                "name": application.name,
                "environment": application.environment,
                "criticality": application.criticality,
                "database_connection_ref": application.database_connection_ref,
                "storage_connection_ref": application.storage_connection_ref,
                "storage_bucket": application.storage_bucket,
            }
        },
    )
    return application


def update_application(
    session: Session, application: Application, payload: ApplicationUpdate
) -> Application:
    changes = payload.model_dump(exclude_unset=True)
    if not changes:
        return application

    merged = {
        "database_connection_ref": changes.get(
            "database_connection_ref", application.database_connection_ref
        ),
        "storage_connection_ref": changes.get(
            "storage_connection_ref", application.storage_connection_ref
        ),
        "storage_bucket": changes.get("storage_bucket", application.storage_bucket),
        "health_check_ref": changes.get("health_check_ref", application.health_check_ref),
    }
    validate_references(**merged)

    for field, value in changes.items():
        setattr(application, field, value)
    application.updated_at = datetime.now(timezone.utc)
    session.commit()
    session.refresh(application)

    logger.info(
        "Application configuration updated",
        extra={
            "context": {
                "application_id": application.application_id,
                "updated_fields": sorted(changes),
            }
        },
    )
    return application


def delete_application(session: Session, application: Application) -> None:
    """Remove only the control plane registration.

    This never touches the company's PostgreSQL database or object storage,
    and it never touches stored backup packages in the repository.

    Registrations that still own backup records are refused rather than
    silently dropping the backup inventory: the operator must decide what
    should happen to that history.
    """
    application_id = application.application_id

    from app.models import Backup

    backup_count = session.execute(
        select(func.count()).select_from(Backup).where(Backup.application_id == application_id)
    ).scalar_one()
    if backup_count:
        raise ApplicationInUseError(
            f"Application '{application_id}' still has {backup_count} backup record(s). "
            "Removing the registration would drop that backup inventory. "
            "The stored backup packages and the company's data are not affected by this refusal."
        )
    session.delete(application)
    session.commit()
    logger.info(
        "Application registration removed (company data untouched)",
        extra={"context": {"application_id": application_id}},
    )


def run_connection_tests(application: Application) -> ConnectionTestResult:
    """Run real database and object-storage checks for a registered application."""
    databases = get_database_registry()
    storages = get_storage_registry()
    checks: list[CheckResult] = []

    db_conn = databases.get(application.database_connection_ref)
    if db_conn is None:
        checks.append(
            CheckResult(
                name="postgresql",
                status="unknown",
                detail=f"Connection reference '{application.database_connection_ref}' is not configured",
            )
        )
    else:
        checks.append(probes.check_postgres(db_conn))

    storage_conn = storages.get(application.storage_connection_ref)
    if storage_conn is None:
        checks.append(
            CheckResult(
                name="object_storage",
                status="unknown",
                detail=f"Connection reference '{application.storage_connection_ref}' is not configured",
            )
        )
    else:
        checks.append(probes.check_object_storage(storage_conn, application.storage_bucket))

    result = ConnectionTestResult(
        application_id=application.application_id,
        overall_status=_aggregate([check.status for check in checks]),
        checked_at=datetime.now(timezone.utc),
        checks=checks,
    )
    logger.info(
        "Connection test completed",
        extra={
            "context": {
                "application_id": application.application_id,
                "overall_status": result.overall_status,
                "results": {check.name: check.status for check in checks},
            }
        },
    )
    return result


def run_application_health(application: Application) -> ConnectionTestResult:
    """Query the registered application's own allowlisted health endpoint."""
    checks: list[CheckResult] = []
    try:
        url = resolve_health_check_url(application.health_check_ref)
    except ValueError as exc:
        checks.append(CheckResult(name="application_health", status="unknown", detail=str(exc)))
    else:
        checks.append(probes.check_http_health(url))

    result = ConnectionTestResult(
        application_id=application.application_id,
        overall_status=_aggregate([check.status for check in checks]),
        checked_at=datetime.now(timezone.utc),
        checks=checks,
    )
    if result.overall_status != "healthy":
        logger.error(
            "Application health check reported a problem",
            extra={
                "context": {
                    "application_id": application.application_id,
                    "overall_status": result.overall_status,
                }
            },
        )
    return result


def _aggregate(statuses: list[str]) -> str:
    if not statuses:
        return "unhealthy"
    if all(status == "healthy" for status in statuses):
        return "healthy"
    if all(status != "healthy" for status in statuses):
        return "unhealthy"
    return "degraded"


def connection_options() -> dict[str, object]:
    return {
        "database_connections": [
            ConnectionSummary(**conn.public_summary()) for conn in get_database_registry().values()
        ],
        "storage_connections": [
            ConnectionSummary(**conn.public_summary()) for conn in get_storage_registry().values()
        ],
        "health_check_refs": sorted(get_allowed_health_check_urls()),
    }
