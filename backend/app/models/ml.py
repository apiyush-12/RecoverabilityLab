"""Phase 5 tables: the model registry and the prediction log.

Two deliberate separations are encoded here.

A **prediction is not a verification**. `MLPrediction` lives in its own
table and touches no column on `Backup`. A backup can sit at
`verification_status = UNTESTED` with a `CRITICAL` predicted risk, or at
`VERIFIED` with a `LOW` one, and neither value is allowed to move the
other. An estimate of what might happen must never be mistaken for a record
of what did.

A **fixture model is not an operational model**. `MLModel.origin` records
whether the training data came from executed backup and recovery
verifications or from a unit-test fixture, and activation refuses anything
that is not `RESEARCH`. Without that column, a pipeline smoke test could
quietly become the model making risk claims about real backups.
"""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import (
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base
from app.models.enums import (
    CALIBRATION_NONE,
    MODEL_ORIGIN_RESEARCH,
    MODEL_TRAINING,
    PREDICTION_AVAILABLE,
    RISK_UNKNOWN,
    UNCERTAINTY_NONE,
)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class MLModel(Base):
    """One trained model version and the evidence behind it.

    Metrics are stored as JSON documents rather than as columns. The metric
    set differs between a classifier and a baseline, and between a dataset
    that supports calibration and one that does not, so a fixed set of
    columns would force a value where honestly there is none.
    """

    __tablename__ = "ml_models"

    model_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    model_name: Mapped[str] = mapped_column(String(120), nullable=False)
    model_type: Mapped[str] = mapped_column(String(40), nullable=False)
    model_version: Mapped[str] = mapped_column(String(40), nullable=False)

    # What it was trained on. A model whose dataset no longer exists is
    # still auditable from these fields.
    dataset_version: Mapped[str] = mapped_column(String(40), nullable=False)
    dataset_checksum: Mapped[str | None] = mapped_column(String(64), nullable=True)
    feature_schema_version: Mapped[str] = mapped_column(String(20), nullable=False)
    # RESEARCH or FIXTURE. Only RESEARCH may be activated.
    origin: Mapped[str] = mapped_column(
        String(20), nullable=False, default=MODEL_ORIGIN_RESEARCH
    )

    training_configuration: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    # Library versions, so a result can be reproduced rather than merely
    # believed.
    software_versions: Mapped[str | None] = mapped_column(Text, nullable=True)
    random_seed: Mapped[int | None] = mapped_column(Integer, nullable=True)

    training_sample_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    validation_sample_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    test_sample_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    training_group_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    positive_sample_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    validation_metrics: Mapped[str | None] = mapped_column(Text, nullable=True)
    test_metrics: Mapped[str | None] = mapped_column(Text, nullable=True)
    calibration_metrics: Mapped[str | None] = mapped_column(Text, nullable=True)
    uncertainty_metrics: Mapped[str | None] = mapped_column(Text, nullable=True)
    feature_importance: Mapped[str | None] = mapped_column(Text, nullable=True)
    selection_rationale: Mapped[str | None] = mapped_column(Text, nullable=True)

    calibration_method: Mapped[str] = mapped_column(
        String(20), nullable=False, default=CALIBRATION_NONE
    )
    uncertainty_method: Mapped[str] = mapped_column(
        String(40), nullable=False, default=UNCERTAINTY_NONE
    )

    # Relative to the configured model directory. Never an absolute path
    # from a caller: joblib deserialisation executes code.
    artifact_location: Mapped[str] = mapped_column(String(300), nullable=False)
    artifact_checksum: Mapped[str | None] = mapped_column(String(64), nullable=True)
    artifact_bytes: Mapped[int | None] = mapped_column(Integer, nullable=True)

    training_duration_seconds: Mapped[float | None] = mapped_column(Float, nullable=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default=MODEL_TRAINING)
    # Nullable rather than boolean-with-default, so a partial unique index
    # can enforce "at most one active model" on SQLite.
    is_active: Mapped[bool] = mapped_column(nullable=False, default=False)
    activated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )

    __table_args__ = (
        UniqueConstraint("model_name", "model_version", name="uq_ml_models_name_version"),
        Index("ix_ml_models_status", "status"),
        Index("ix_ml_models_dataset_version", "dataset_version"),
        Index("ix_ml_models_created_at", "created_at"),
    )

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<MLModel {self.model_id} {self.model_type} {self.status}>"


class MLPrediction(Base):
    """One risk estimate for one backup, at one moment, by one model.

    Predictions accumulate; they are never overwritten. Re-predicting a
    backup after activating a different model adds a row, so the history of
    what was believed, and when, stays readable.
    """

    __tablename__ = "ml_predictions"

    prediction_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    backup_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("backups.backup_id", ondelete="CASCADE"), nullable=False
    )
    application_id: Mapped[str] = mapped_column(String(64), nullable=False)
    model_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("ml_models.model_id", ondelete="SET NULL"), nullable=True
    )
    model_version: Mapped[str | None] = mapped_column(String(80), nullable=True)
    feature_schema_version: Mapped[str | None] = mapped_column(String(20), nullable=True)
    # The snapshot the prediction was computed from, so the inputs behind a
    # past estimate can be recovered exactly.
    feature_snapshot_id: Mapped[int | None] = mapped_column(Integer, nullable=True)

    # Null whenever prediction_status is not AVAILABLE. There is no default
    # probability: an unavailable prediction returns a reason, not a number.
    failure_probability: Mapped[float | None] = mapped_column(Float, nullable=True)
    uncertainty_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    ensemble_std: Mapped[float | None] = mapped_column(Float, nullable=True)
    ensemble_mean: Mapped[float | None] = mapped_column(Float, nullable=True)
    risk_level: Mapped[str] = mapped_column(String(20), nullable=False, default=RISK_UNKNOWN)

    prediction_status: Mapped[str] = mapped_column(
        String(40), nullable=False, default=PREDICTION_AVAILABLE
    )
    status_detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    input_quality_flags: Mapped[str | None] = mapped_column(Text, nullable=True)
    risk_indicators: Mapped[str | None] = mapped_column(Text, nullable=True)

    inference_duration_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    predicted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )

    __table_args__ = (
        Index("ix_ml_predictions_backup_id", "backup_id"),
        Index("ix_ml_predictions_application_id", "application_id"),
        Index("ix_ml_predictions_predicted_at", "predicted_at"),
        Index("ix_ml_predictions_model_id", "model_id"),
    )

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return (
            f"<MLPrediction {self.prediction_id} {self.backup_id} "
            f"{self.prediction_status}>"
        )
