"""Orchestration between the API layer and the ML internals.

The API layer should not know about joblib, artifact paths or metric
dictionaries, and the ML internals should not know about HTTP. Everything
in between lives here: shaping model records into plain dictionaries,
deciding what the status endpoint says when no model exists, and refusing
activation for the reasons the registry gives.
"""
from __future__ import annotations

import json
import logging
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.ml import inference, registry
from app.ml.config import risk_thresholds
from app.ml.inference import NO_MODEL_MESSAGE
from app.models import Backup, DatasetVersion, MLModel, MLPrediction
from app.models.enums import (
    MODEL_ORIGIN_RESEARCH,
    PREDICTION_AVAILABLE,
    RISK_LEVELS,
)
from app.research.schema import FEATURE_SCHEMA_VERSION

logger = logging.getLogger("control_plane.ml.service")


class MLServiceError(RuntimeError):
    """Raised for a caller error the API turns into a 4xx."""


def _loads(payload: str | None, default: Any = None) -> Any:
    if not payload:
        return default
    try:
        return json.loads(payload)
    except (TypeError, ValueError):
        return default


# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------


def model_summary(record: MLModel) -> dict[str, Any]:
    """The short form, for lists. No artifact paths, no raw configuration."""
    test = _loads(record.test_metrics, {}) or {}
    validation = _loads(record.validation_metrics, {}) or {}
    headline = test or validation
    return {
        "model_id": record.model_id,
        "model_name": record.model_name,
        "model_type": record.model_type,
        "model_version": record.model_version,
        "origin": record.origin,
        "status": record.status,
        "is_active": record.is_active,
        "dataset_version": record.dataset_version,
        "feature_schema_version": record.feature_schema_version,
        "schema_compatible": record.feature_schema_version == FEATURE_SCHEMA_VERSION,
        "activatable": (
            record.origin == MODEL_ORIGIN_RESEARCH
            and record.feature_schema_version == FEATURE_SCHEMA_VERSION
        ),
        "training_sample_count": record.training_sample_count,
        "positive_sample_count": record.positive_sample_count,
        "training_group_count": record.training_group_count,
        "calibration_method": record.calibration_method,
        "uncertainty_method": record.uncertainty_method,
        "headline_metrics": {
            "partition": headline.get("partition"),
            "recall": (headline.get("classification") or {}).get("recall"),
            "precision": (headline.get("classification") or {}).get("precision"),
            "average_precision": (headline.get("ranking") or {}).get(
                "average_precision"
            ),
            "roc_auc": (headline.get("ranking") or {}).get("roc_auc"),
            "brier_score": (headline.get("calibration") or {}).get("brier_score"),
        },
        "created_at": record.created_at.isoformat() if record.created_at else None,
        "activated_at": (
            record.activated_at.isoformat() if record.activated_at else None
        ),
    }


def model_detail(record: MLModel) -> dict[str, Any]:
    detail = model_summary(record)
    detail.update(
        {
            "training_configuration": _loads(record.training_configuration, {}),
            "software_versions": _loads(record.software_versions, {}),
            "random_seed": record.random_seed,
            "dataset_checksum": record.dataset_checksum,
            "validation_sample_count": record.validation_sample_count,
            "test_sample_count": record.test_sample_count,
            "selection_rationale": record.selection_rationale,
            "feature_importance": _loads(record.feature_importance, {}),
            "artifact_checksum": record.artifact_checksum,
            "artifact_bytes": record.artifact_bytes,
            "training_duration_seconds": record.training_duration_seconds,
            "error_message": record.error_message,
            "notes": record.notes,
        }
    )
    return detail


def model_metrics(record: MLModel) -> dict[str, Any]:
    """Everything evaluated, with its partition attached.

    Validation and test are kept apart deliberately. Validation drove the
    choice of model and the calibration fit, so it is optimistic by
    construction; the test split was read once, after selection.
    """
    return {
        "model_id": record.model_id,
        "model_version": record.model_version,
        "origin": record.origin,
        "validation_metrics": _loads(record.validation_metrics, {}),
        "test_metrics": _loads(record.test_metrics, None),
        "calibration": _loads(record.calibration_metrics, {}),
        "uncertainty": _loads(record.uncertainty_metrics, {}),
        "feature_importance": _loads(record.feature_importance, {}),
        "selection_rationale": record.selection_rationale,
        "interpretation_note": (
            "Validation metrics are optimistic: the validation split chose the "
            "model and fitted the calibrator. The test split was evaluated once, "
            "after selection, and is the honest estimate."
        ),
    }


def list_models(session: Session, *, limit: int = 50) -> list[dict[str, Any]]:
    return [model_summary(record) for record in registry.list_models(session, limit=limit)]


def get_model_or_error(session: Session, model_id: str) -> MLModel:
    record = registry.get_model(session, model_id)
    if record is None:
        raise MLServiceError(f"model {model_id} was not found")
    return record


def compare_models(session: Session, *, limit: int = 20) -> dict[str, Any]:
    """Side-by-side table across registered models.

    Sorted by average precision on the most honest partition each model
    has, not by accuracy: with few failures in the data, accuracy rewards
    a model that predicts "recoverable" every time.
    """
    rows = [model_summary(record) for record in registry.list_models(session, limit=limit)]
    rows.sort(
        key=lambda row: (
            row["headline_metrics"].get("average_precision") is None,
            -(row["headline_metrics"].get("average_precision") or 0.0),
        )
    )
    return {
        "models": rows,
        "ranked_by": "average_precision",
        "note": (
            "Ranked by average precision rather than accuracy. Restore failures "
            "are the minority class, so accuracy can be high for a model that "
            "never predicts one."
        ),
    }


def activate_model(session: Session, model_id: str) -> dict[str, Any]:
    record = get_model_or_error(session, model_id)
    try:
        activated = registry.activate(session, record)
    except registry.RegistryError as exc:
        raise MLServiceError(str(exc)) from exc
    return model_detail(activated)


def deactivate_model(session: Session, model_id: str) -> dict[str, Any]:
    record = get_model_or_error(session, model_id)
    if not record.is_active:
        raise MLServiceError(f"model {model_id} is not active")
    return model_detail(registry.deactivate(session, record))


# ---------------------------------------------------------------------------
# Status
# ---------------------------------------------------------------------------


def status(session: Session) -> dict[str, Any]:
    """What the frontend needs to decide between a risk view and an empty state."""
    settings = get_settings()
    active = registry.active_model(session)
    model_count = session.execute(
        select(func.count()).select_from(MLModel)
    ).scalar_one()
    research_models = session.execute(
        select(func.count())
        .select_from(MLModel)
        .where(MLModel.origin == MODEL_ORIGIN_RESEARCH)
    ).scalar_one()
    dataset_count = session.execute(
        select(func.count()).select_from(DatasetVersion)
    ).scalar_one()
    prediction_count = session.execute(
        select(func.count()).select_from(MLPrediction)
    ).scalar_one()

    thresholds = risk_thresholds()
    available = settings.ml_enabled and active is not None
    return {
        "ml_enabled": settings.ml_enabled,
        "prediction_available": available,
        "active_model": model_summary(active) if active else None,
        "registered_model_count": model_count,
        "research_model_count": research_models,
        "dataset_version_count": dataset_count,
        "prediction_count": prediction_count,
        "feature_schema_version": FEATURE_SCHEMA_VERSION,
        "risk_thresholds": {
            "medium": thresholds.medium,
            "high": thresholds.high,
            "critical": thresholds.critical,
            "provisional": thresholds.provisional,
        },
        "empty_state_message": None if available else NO_MODEL_MESSAGE,
    }


# ---------------------------------------------------------------------------
# Predictions
# ---------------------------------------------------------------------------


def prediction_to_dict(record: MLPrediction) -> dict[str, Any]:
    return {
        "prediction_id": record.prediction_id,
        "backup_id": record.backup_id,
        "application_id": record.application_id,
        "model_id": record.model_id,
        "model_version": record.model_version,
        "feature_schema_version": record.feature_schema_version,
        "failure_probability": record.failure_probability,
        "risk_level": record.risk_level,
        "uncertainty_score": record.uncertainty_score,
        "ensemble_mean": record.ensemble_mean,
        "ensemble_std": record.ensemble_std,
        "prediction_status": record.prediction_status,
        "status_detail": record.status_detail,
        "input_quality_flags": _loads(record.input_quality_flags, []),
        "risk_indicators": _loads(record.risk_indicators, []),
        "inference_duration_ms": record.inference_duration_ms,
        "predicted_at": (
            record.predicted_at.isoformat() if record.predicted_at else None
        ),
        "uncertainty_note": inference.UNCERTAINTY_NOTE,
    }


def predict_backup(session: Session, backup: Backup) -> dict[str, Any]:
    result = inference.predict_backup(session, backup)
    return result.as_dict()


def predict_for_backup_safely(session: Session, backup: Backup) -> None:
    """Predict as a side effect of a backup workflow, swallowing every failure.

    A risk estimate is advisory. A backup that completed successfully must
    not be reported as failed because a model could not be loaded, so this
    never raises and never touches the backup record.
    """
    try:
        inference.predict_backup(session, backup)
    except Exception as exc:  # noqa: BLE001 - advisory path, must not escape
        logger.warning(
            "Post-backup risk prediction failed and was ignored",
            extra={"context": {"backup_id": backup.backup_id, "error": str(exc)}},
        )


def backup_predictions(
    session: Session, backup_id: str, *, limit: int = 20
) -> dict[str, Any]:
    history = inference.prediction_history(session, backup_id, limit=limit)
    latest = history[0] if history else None
    return {
        "backup_id": backup_id,
        "latest": prediction_to_dict(latest) if latest else None,
        "history": [prediction_to_dict(record) for record in history],
        "empty_state_message": None if latest else NO_MODEL_MESSAGE,
    }


def prediction_feed(
    session: Session,
    *,
    limit: int = 50,
    application_id: str | None = None,
    risk: str | None = None,
) -> dict[str, Any]:
    if risk is not None and risk not in RISK_LEVELS:
        raise MLServiceError(f"unknown risk level {risk!r}")
    records = inference.recent_predictions(
        session, limit=limit, application_id=application_id, risk=risk
    )
    available = [r for r in records if r.prediction_status == PREDICTION_AVAILABLE]
    distribution = {level: 0 for level in RISK_LEVELS}
    for record in available:
        distribution[record.risk_level] = distribution.get(record.risk_level, 0) + 1
    return {
        "predictions": [prediction_to_dict(record) for record in records],
        "count": len(records),
        "risk_distribution": distribution,
        "note": (
            "A predicted risk level is an estimate from pre-verification "
            "metadata. It never replaces a recovery verification result."
        ),
    }


__all__ = [
    "MLServiceError",
    "activate_model",
    "backup_predictions",
    "compare_models",
    "deactivate_model",
    "get_model_or_error",
    "list_models",
    "model_detail",
    "model_metrics",
    "model_summary",
    "predict_backup",
    "predict_for_backup_safely",
    "prediction_feed",
    "prediction_to_dict",
    "status",
]
