"""Risk prediction for a single backup, or a bounded batch of them.

Three rules shape this module.

A prediction is an estimate, never a verification. Nothing here writes to
a backup, a verification or any artifact. The only row it creates is an
``ml_predictions`` row.

When a prediction cannot be made, it says so. There is no default
probability, no "0.5 because we do not know", and no risk band invented
to fill a gap in the UI. An unavailable prediction carries a status, a
reason, and a null probability.

An unfamiliar input is reported, not silently scored. Values outside the
training range, categories never seen during training, and missing
history all raise flags that travel with the prediction.
"""
from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.ml import registry
from app.ml.config import ConfigError, risk_level, risk_thresholds
from app.ml.explainability import risk_indicators
from app.ml.preprocessing import MISSING_CATEGORY, PreprocessingError, build_frame
from app.ml.uncertainty import ambiguity_score
from app.models import Backup, MLModel, MLPrediction
from app.models.enums import (
    BACKUP_COMPLETED,
    INPUT_MANY_MISSING,
    INPUT_NO_HISTORY,
    INPUT_OUT_OF_RANGE,
    INPUT_UNSEEN_CATEGORY,
    PREDICTION_AVAILABLE,
    PREDICTION_ERROR,
    PREDICTION_ID_PREFIX,
    PREDICTION_INCOMPATIBLE_SCHEMA,
    PREDICTION_INSUFFICIENT_DATA,
    PREDICTION_MODEL_UNAVAILABLE,
    RISK_UNKNOWN,
)
from app.research.features import FeatureExtractionError, extract_features
from app.research.schema import FEATURE_SCHEMA_VERSION

logger = logging.getLogger("control_plane.ml.inference")

# A record missing more than this share of its predictors is scored, but
# flagged: the imputed values would be carrying most of the prediction.
MANY_MISSING_RATIO = 0.4

NO_MODEL_MESSAGE = (
    "No trained operational model is available. Generate a validated research "
    "dataset and train a model before enabling risk prediction."
)
DISABLED_MESSAGE = (
    "Risk prediction is disabled in this deployment (ML_ENABLED is false)."
)


class InferenceError(RuntimeError):
    """Raised only for programming errors, not for unavailable predictions."""


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class PredictionResult:
    """One backup's prediction, available or not.

    ``failure_probability`` is None whenever ``status`` is anything other
    than AVAILABLE. Callers must not substitute a number for it.
    """

    backup_id: str
    application_id: str | None
    status: str
    status_detail: str | None = None
    failure_probability: float | None = None
    risk_level: str = RISK_UNKNOWN
    uncertainty_score: float | None = None
    ensemble_mean: float | None = None
    ensemble_std: float | None = None
    ambiguity: float | None = None
    model_id: str | None = None
    model_version: str | None = None
    feature_schema_version: str | None = None
    input_quality_flags: list[str] = field(default_factory=list)
    risk_indicators: list[dict[str, Any]] = field(default_factory=list)
    uncertainty_note: str | None = None
    inference_duration_ms: int | None = None
    predicted_at: datetime | None = None
    prediction_id: str | None = None

    @property
    def available(self) -> bool:
        return self.status == PREDICTION_AVAILABLE

    def as_dict(self) -> dict[str, Any]:
        return {
            "prediction_id": self.prediction_id,
            "backup_id": self.backup_id,
            "application_id": self.application_id,
            "prediction_status": self.status,
            "status_detail": self.status_detail,
            "failure_probability": self.failure_probability,
            "risk_level": self.risk_level,
            "uncertainty_score": self.uncertainty_score,
            "ensemble_mean": self.ensemble_mean,
            "ensemble_std": self.ensemble_std,
            "ambiguity": self.ambiguity,
            "model_id": self.model_id,
            "model_version": self.model_version,
            "feature_schema_version": self.feature_schema_version,
            "input_quality_flags": list(self.input_quality_flags),
            "risk_indicators": list(self.risk_indicators),
            "uncertainty_note": self.uncertainty_note,
            "inference_duration_ms": self.inference_duration_ms,
            "predicted_at": self.predicted_at.isoformat()
            if self.predicted_at
            else None,
        }


UNCERTAINTY_NOTE = (
    "The uncertainty score is the disagreement between models fitted on "
    "resampled workload groups. It is not a confidence interval, and a low "
    "score is not evidence that the prediction is correct."
)


# ---------------------------------------------------------------------------
# Input quality
# ---------------------------------------------------------------------------


def input_quality_flags(
    features: dict[str, Any],
    feature_columns: list[str],
    distribution: Any,
) -> list[str]:
    """Flag the ways this record is unlike the training data.

    These are unfamiliarity signals, not a statistical drift test. They
    exist so a prediction on an input the model has never seen anything
    like is visibly marked rather than presented with the same confidence
    as a routine one.
    """
    flags: list[str] = []
    predictors = [name for name in feature_columns if name in features]
    if predictors:
        missing = sum(1 for name in predictors if features.get(name) is None)
        if missing / len(predictors) > MANY_MISSING_RATIO:
            flags.append(INPUT_MANY_MISSING)

    history_fields = (
        "previous_backup_count",
        "previous_verification_count",
        "previous_verification_failure_rate",
    )
    present = [features.get(name) for name in history_fields]
    if all(value in (None, 0) for value in present):
        flags.append(INPUT_NO_HISTORY)

    if distribution is not None:
        ranges = getattr(distribution, "numeric_ranges", {}) or {}
        categories = getattr(distribution, "categories", {}) or {}
        for name, bounds in ranges.items():
            value = features.get(name)
            if value is None or isinstance(value, bool):
                continue
            try:
                numeric = float(value)
            except (TypeError, ValueError):
                continue
            low = bounds.get("min")
            high = bounds.get("max")
            if low is not None and numeric < low:
                flags.append(INPUT_OUT_OF_RANGE)
                break
            if high is not None and numeric > high:
                flags.append(INPUT_OUT_OF_RANGE)
                break
        for name, seen in categories.items():
            raw = features.get(name)
            value = MISSING_CATEGORY if raw is None else str(raw)
            if seen and value not in seen:
                flags.append(INPUT_UNSEEN_CATEGORY)
                break
    return flags


# ---------------------------------------------------------------------------
# Prediction
# ---------------------------------------------------------------------------


def _next_prediction_id(session: Session) -> str:
    count = len(list(session.execute(select(MLPrediction.prediction_id)).scalars()))
    return f"{PREDICTION_ID_PREFIX}{count + 1:06d}"


def _persist(
    session: Session,
    result: PredictionResult,
    *,
    snapshot_id: int | None = None,
) -> PredictionResult:
    record = MLPrediction(
        prediction_id=_next_prediction_id(session),
        backup_id=result.backup_id,
        application_id=result.application_id,
        model_id=result.model_id,
        model_version=result.model_version,
        feature_schema_version=result.feature_schema_version,
        feature_snapshot_id=snapshot_id,
        failure_probability=result.failure_probability,
        uncertainty_score=result.uncertainty_score,
        ensemble_std=result.ensemble_std,
        ensemble_mean=result.ensemble_mean,
        risk_level=result.risk_level,
        prediction_status=result.status,
        status_detail=result.status_detail,
        input_quality_flags=json.dumps(result.input_quality_flags),
        risk_indicators=json.dumps(result.risk_indicators, default=str),
        inference_duration_ms=result.inference_duration_ms,
        predicted_at=result.predicted_at or _utcnow(),
    )
    session.add(record)
    session.commit()
    session.refresh(record)
    result.prediction_id = record.prediction_id
    result.predicted_at = record.predicted_at
    return result


def _unavailable(
    backup: Backup,
    status: str,
    detail: str,
    *,
    model: MLModel | None = None,
) -> PredictionResult:
    return PredictionResult(
        backup_id=backup.backup_id,
        application_id=backup.application_id,
        status=status,
        status_detail=detail,
        failure_probability=None,
        risk_level=RISK_UNKNOWN,
        model_id=model.model_id if model else None,
        model_version=model.model_version if model else None,
        feature_schema_version=FEATURE_SCHEMA_VERSION,
        predicted_at=_utcnow(),
    )


def predict_backup(
    session: Session,
    backup: Backup,
    *,
    persist: bool = True,
    as_of: datetime | None = None,
    model: MLModel | None = None,
) -> PredictionResult:
    """Estimate the restore-failure probability for one completed backup.

    Returns a result in every case. Failure to predict is a status on the
    result, not an exception, because a caller in a backup workflow must
    be able to carry on untouched.
    """
    settings = get_settings()
    started = time.perf_counter()

    if not settings.ml_enabled:
        result = _unavailable(backup, PREDICTION_MODEL_UNAVAILABLE, DISABLED_MESSAGE)
        return _persist(session, result) if persist else result

    if backup.status != BACKUP_COMPLETED:
        result = _unavailable(
            backup,
            PREDICTION_INSUFFICIENT_DATA,
            f"backup {backup.backup_id} is {backup.status}; risk is predicted only "
            "for completed backups",
        )
        return _persist(session, result) if persist else result

    record = model or registry.active_model(session)
    if record is None:
        result = _unavailable(backup, PREDICTION_MODEL_UNAVAILABLE, NO_MODEL_MESSAGE)
        return _persist(session, result) if persist else result

    if record.feature_schema_version != FEATURE_SCHEMA_VERSION:
        result = _unavailable(
            backup,
            PREDICTION_INCOMPATIBLE_SCHEMA,
            f"active model {record.model_id} was trained under feature schema "
            f"{record.feature_schema_version}, but this build produces "
            f"{FEATURE_SCHEMA_VERSION}. Retrain before predicting.",
            model=record,
        )
        return _persist(session, result) if persist else result

    try:
        bundle = registry.load_bundle(record)
    except registry.RegistryError as exc:
        result = _unavailable(
            backup, PREDICTION_MODEL_UNAVAILABLE, str(exc), model=record
        )
        return _persist(session, result) if persist else result

    try:
        features = extract_features(session, backup, as_of=as_of)
        features.pop("_provenance", None)
    except FeatureExtractionError as exc:
        result = _unavailable(
            backup,
            PREDICTION_INSUFFICIENT_DATA,
            f"features could not be extracted: {exc}",
            model=record,
        )
        return _persist(session, result) if persist else result

    try:
        frame = build_frame([features], bundle.feature_columns)
        probability = float(bundle.estimator.predict_proba(frame)[0][1])
    except (PreprocessingError, ValueError, KeyError, AttributeError) as exc:
        logger.warning(
            "Inference failed",
            extra={
                "context": {
                    "backup_id": backup.backup_id,
                    "model_id": record.model_id,
                    "error": str(exc),
                }
            },
        )
        result = _unavailable(
            backup,
            PREDICTION_ERROR,
            f"the model could not score this backup: {exc}",
            model=record,
        )
        return _persist(session, result) if persist else result

    ensemble_mean = ensemble_std = uncertainty = None
    if bundle.ensemble is not None:
        try:
            estimate = bundle.ensemble.predict(frame)[0]
            ensemble_mean = round(estimate.mean, 6)
            ensemble_std = round(estimate.std, 6)
            uncertainty = estimate.uncertainty_score
        except (ValueError, KeyError, AttributeError) as exc:
            # A missing uncertainty estimate degrades the answer but does
            # not invalidate the calibrated probability, which is reported
            # on its own rather than being replaced by the ensemble mean.
            logger.warning(
                "Uncertainty estimation failed",
                extra={"context": {"backup_id": backup.backup_id, "error": str(exc)}},
            )

    try:
        thresholds = risk_thresholds()
    except ConfigError as exc:
        result = _unavailable(
            backup, PREDICTION_ERROR, f"risk thresholds are misconfigured: {exc}",
            model=record,
        )
        return _persist(session, result) if persist else result

    flags = input_quality_flags(features, bundle.feature_columns, bundle.distribution)
    top = [
        entry.get("feature")
        for entry in json.loads(record.feature_importance or "{}").get(
            "global_importance", []
        )
        if entry.get("feature")
    ]
    indicators = [
        indicator.as_dict()
        for indicator in risk_indicators(
            features, bundle.distribution, top_features=top
        )
    ]

    result = PredictionResult(
        backup_id=backup.backup_id,
        application_id=backup.application_id,
        status=PREDICTION_AVAILABLE,
        status_detail=None,
        failure_probability=round(probability, 6),
        risk_level=risk_level(probability, thresholds),
        uncertainty_score=uncertainty,
        ensemble_mean=ensemble_mean,
        ensemble_std=ensemble_std,
        ambiguity=ambiguity_score(probability),
        model_id=record.model_id,
        model_version=record.model_version,
        feature_schema_version=record.feature_schema_version,
        input_quality_flags=flags,
        risk_indicators=indicators,
        uncertainty_note=UNCERTAINTY_NOTE,
        inference_duration_ms=int((time.perf_counter() - started) * 1000),
        predicted_at=_utcnow(),
    )
    return _persist(session, result) if persist else result


def predict_backups(
    session: Session,
    backups: list[Backup],
    *,
    persist: bool = True,
) -> list[PredictionResult]:
    """Score a bounded batch. The bound is a setting, not a suggestion."""
    settings = get_settings()
    if len(backups) > settings.ml_max_batch_size:
        raise InferenceError(
            f"batch of {len(backups)} exceeds the configured maximum of "
            f"{settings.ml_max_batch_size}"
        )
    return [predict_backup(session, backup, persist=persist) for backup in backups]


# ---------------------------------------------------------------------------
# Reading predictions back
# ---------------------------------------------------------------------------


def latest_prediction(session: Session, backup_id: str) -> MLPrediction | None:
    return session.execute(
        select(MLPrediction)
        .where(MLPrediction.backup_id == backup_id)
        .order_by(MLPrediction.predicted_at.desc(), MLPrediction.prediction_id.desc())
        .limit(1)
    ).scalar_one_or_none()


def prediction_history(
    session: Session, backup_id: str, *, limit: int = 20
) -> list[MLPrediction]:
    return list(
        session.execute(
            select(MLPrediction)
            .where(MLPrediction.backup_id == backup_id)
            .order_by(
                MLPrediction.predicted_at.desc(), MLPrediction.prediction_id.desc()
            )
            .limit(limit)
        ).scalars()
    )


def recent_predictions(
    session: Session,
    *,
    limit: int = 50,
    application_id: str | None = None,
    risk: str | None = None,
) -> list[MLPrediction]:
    query = select(MLPrediction)
    if application_id:
        query = query.where(MLPrediction.application_id == application_id)
    if risk:
        query = query.where(MLPrediction.risk_level == risk)
    query = query.order_by(
        MLPrediction.predicted_at.desc(), MLPrediction.prediction_id.desc()
    ).limit(limit)
    return list(session.execute(query).scalars())


__all__ = [
    "DISABLED_MESSAGE",
    "InferenceError",
    "MANY_MISSING_RATIO",
    "NO_MODEL_MESSAGE",
    "PredictionResult",
    "UNCERTAINTY_NOTE",
    "input_quality_flags",
    "latest_prediction",
    "predict_backup",
    "predict_backups",
    "prediction_history",
    "recent_predictions",
]
