"""Test-only builders for the Phase 6 scheduler suites.

Everything here is a fixture. Backups, verification runs, models and
predictions are written straight into the temporary control plane database
so the scheduler can be exercised without Docker. Model rows created here
have no artifact; a model relabelled RESEARCH exists only inside a test.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy.orm import Session

from app.models import Application, Backup, MLModel, MLPrediction, VerificationRun
from app.models.enums import MODEL_ORIGIN_RESEARCH
from app.research.schema import FEATURE_SCHEMA_VERSION
from app.scheduling.algorithms import SchedulingCandidate

# The real clock, fixed at import: dispatch-time rechecks use the real clock
# too, so fixture timestamps must sit in the same timeline.
NOW = datetime.now(timezone.utc).replace(microsecond=0)


def make_application(
    session: Session,
    application_id: str = "invoice-management",
    *,
    criticality: str = "high",
    research: bool = False,
) -> Application:
    application = Application(
        application_id=application_id,
        name=application_id.replace("-", " ").title(),
        environment="development",
        criticality=criticality,
        database_type="postgresql",
        database_connection_ref="research_postgres" if research else "demo_postgres",
        storage_type="s3_compatible",
        storage_connection_ref="research_s3" if research else "demo_s3",
        storage_bucket="research-invoices" if research else "company-invoices",
        health_check_ref="research_app_health" if research else "demo_app_health",
    )
    session.add(application)
    session.commit()
    return application


def make_backup(
    session: Session,
    backup_id: str,
    application_id: str = "invoice-management",
    *,
    status: str = "COMPLETED",
    verification_status: str = "UNTESTED",
    created_at: datetime | None = None,
    last_verification_at: datetime | None = None,
    last_verified_at: datetime | None = None,
    manifest: bool = True,
    total_size_bytes: int | None = 50_000_000,
    file_count: int = 20,
    warning_count: int = 0,
    size_change_ratio: float | None = None,
    file_count_change: int | None = None,
    repository_prefix: str | None = None,
    criticality: str = "high",
) -> Backup:
    created = created_at or NOW - timedelta(hours=2)
    backup = Backup(
        backup_id=backup_id,
        application_id=application_id,
        backup_type="FULL",
        trigger_type="MANUAL",
        status=status,
        verification_status=verification_status,
        consistency_mode="COORDINATED_WRITE_PAUSE",
        backup_method="pg_dump_custom_format",
        repository_bucket="recoverability-backups",
        repository_prefix=repository_prefix or f"applications/{application_id}/{backup_id}",
        manifest_location=(
            f"s3://recoverability-backups/applications/{application_id}/{backup_id}/manifest.json"
            if manifest
            else None
        ),
        database_size_bytes=1024,
        database_sha256="a" * 64,
        object_storage_size_bytes=2048,
        total_size_bytes=total_size_bytes,
        file_count=file_count,
        warning_count=warning_count,
        size_change_ratio=size_change_ratio,
        file_count_change=file_count_change,
        database_type="postgresql",
        application_criticality=criticality,
        started_at=created,
        completed_at=created,
        created_at=created,
        duration_seconds=12.0,
        last_verification_at=last_verification_at,
        last_verified_at=last_verified_at,
    )
    session.add(backup)
    session.commit()
    return backup


def make_run(
    session: Session,
    verification_id: str,
    backup_id: str,
    application_id: str = "invoice-management",
    *,
    status: str = "PASSED",
    duration: float | None = 300.0,
    completed_at: datetime | None = None,
) -> VerificationRun:
    completed = completed_at or NOW - timedelta(days=1)
    run = VerificationRun(
        verification_id=verification_id,
        backup_id=backup_id,
        application_id=application_id,
        status=status,
        stage="VERIFICATION_FINISHED",
        queued_at=completed - timedelta(seconds=(duration or 10) + 5),
        started_at=completed - timedelta(seconds=duration or 10),
        completed_at=completed,
        duration_seconds=duration,
        cleanup_status="COMPLETED",
    )
    session.add(run)
    session.commit()
    return run


def make_research_model(
    session: Session,
    model_id: str = "ML-0001",
    *,
    origin: str = MODEL_ORIGIN_RESEARCH,
    active: bool = True,
    schema: str = FEATURE_SCHEMA_VERSION,
) -> MLModel:
    """A registry row with no artifact. Test-only; never trained on anything."""
    model = MLModel(
        model_id=model_id,
        model_name="rf",
        model_type="RANDOM_FOREST",
        model_version=f"v{model_id[-3:]}",
        dataset_version="test-only",
        feature_schema_version=schema,
        origin=origin,
        artifact_location=f"rf-{model_id}",
        status="ACTIVE" if active else "READY",
        is_active=active,
    )
    session.add(model)
    session.commit()
    return model


def make_prediction(
    session: Session,
    prediction_id: str,
    backup_id: str,
    model: MLModel,
    *,
    probability: float | None = 0.3,
    uncertainty: float | None = 0.2,
    flags: list[str] | None = None,
    predicted_at: datetime | None = None,
    status: str = "AVAILABLE",
    application_id: str = "invoice-management",
) -> MLPrediction:
    prediction = MLPrediction(
        prediction_id=prediction_id,
        backup_id=backup_id,
        application_id=application_id,
        model_id=model.model_id,
        model_version=model.model_version,
        feature_schema_version=model.feature_schema_version,
        failure_probability=probability,
        uncertainty_score=uncertainty,
        risk_level="LOW",
        prediction_status=status,
        input_quality_flags=json.dumps(flags or []),
        predicted_at=predicted_at or NOW - timedelta(minutes=5),
    )
    session.add(prediction)
    session.commit()
    return prediction


def candidate(candidate_id: str, **overrides: Any) -> SchedulingCandidate:
    values: dict[str, Any] = {
        "candidate_id": candidate_id,
        "application_id": "app",
        "estimated_cost_seconds": 100.0,
        "age_hours": 10.0,
        "staleness_hours": 10.0,
        "never_verified": True,
        "failure_probability": 0.2,
        "uncertainty_score": 0.1,
        "prediction_available": True,
        "unfamiliar_input": False,
        "criticality": 0.75,
        "dependency_indicator": 0.5,
        "urgency": 0.1,
        "overdue": False,
        "rule_findings": (),
    }
    values.update(overrides)
    return SchedulingCandidate(**values)
