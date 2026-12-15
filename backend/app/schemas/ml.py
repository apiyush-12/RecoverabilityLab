"""Pydantic schemas for the risk-prediction API.

Nothing here accepts a filesystem path, a model artifact, or a URL. A
model is referred to by its registered identifier only, so there is no
request shape that could ask the server to load an artifact of the
caller's choosing.

``failure_probability`` is optional everywhere on purpose. When a
prediction is unavailable the field is null and ``status_detail`` says
why; it is never filled with a placeholder number.
"""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

RiskLevel = Literal["LOW", "MEDIUM", "HIGH", "CRITICAL", "UNKNOWN"]
PredictionStatus = Literal[
    "AVAILABLE",
    "INSUFFICIENT_DATA",
    "MODEL_UNAVAILABLE",
    "INCOMPATIBLE_SCHEMA",
    "ERROR",
]
ModelOrigin = Literal["RESEARCH", "FIXTURE"]


class RiskThresholdsOut(BaseModel):
    medium: float
    high: float
    critical: float
    provisional: bool = Field(
        description="True while the bands are development defaults rather than "
        "values chosen from validation evidence."
    )


class HeadlineMetricsOut(BaseModel):
    partition: str | None = None
    recall: float | None = None
    precision: float | None = None
    average_precision: float | None = None
    roc_auc: float | None = None
    brier_score: float | None = None


class ModelSummaryOut(BaseModel):
    model_config = ConfigDict(protected_namespaces=())

    model_id: str
    model_name: str
    model_type: str
    model_version: str
    origin: ModelOrigin
    status: str
    is_active: bool
    dataset_version: str | None = None
    feature_schema_version: str
    schema_compatible: bool
    activatable: bool = Field(
        description="False for a model trained on unit-test fixtures, or trained "
        "under a different feature schema. Such a model can never be activated."
    )
    training_sample_count: int | None = None
    positive_sample_count: int | None = None
    training_group_count: int | None = None
    calibration_method: str | None = None
    uncertainty_method: str | None = None
    headline_metrics: HeadlineMetricsOut
    created_at: str | None = None
    activated_at: str | None = None


class ModelDetailOut(ModelSummaryOut):
    training_configuration: dict[str, Any] = Field(default_factory=dict)
    software_versions: dict[str, Any] = Field(default_factory=dict)
    random_seed: int | None = None
    dataset_checksum: str | None = None
    validation_sample_count: int | None = None
    test_sample_count: int | None = None
    selection_rationale: str | None = None
    feature_importance: dict[str, Any] = Field(default_factory=dict)
    artifact_checksum: str | None = None
    artifact_bytes: int | None = None
    training_duration_seconds: float | None = None
    error_message: str | None = None
    notes: str | None = None


class ModelListOut(BaseModel):
    models: list[ModelSummaryOut]
    count: int


class ModelComparisonOut(BaseModel):
    models: list[ModelSummaryOut]
    ranked_by: str
    note: str


class ModelMetricsOut(BaseModel):
    model_config = ConfigDict(protected_namespaces=())

    model_id: str
    model_version: str
    origin: ModelOrigin
    validation_metrics: dict[str, Any] = Field(default_factory=dict)
    test_metrics: dict[str, Any] | None = None
    calibration: dict[str, Any] = Field(default_factory=dict)
    uncertainty: dict[str, Any] = Field(default_factory=dict)
    feature_importance: dict[str, Any] = Field(default_factory=dict)
    selection_rationale: str | None = None
    interpretation_note: str


class MLStatusOut(BaseModel):
    ml_enabled: bool
    prediction_available: bool
    active_model: ModelSummaryOut | None = None
    registered_model_count: int
    research_model_count: int
    dataset_version_count: int
    prediction_count: int
    feature_schema_version: str
    risk_thresholds: RiskThresholdsOut
    empty_state_message: str | None = Field(
        default=None,
        description="Set whenever no operational model is available. The "
        "frontend shows this instead of inventing a risk figure.",
    )


class RiskIndicatorOut(BaseModel):
    feature: str
    value: Any = None
    description: str
    kind: str


class PredictionOut(BaseModel):
    model_config = ConfigDict(protected_namespaces=())

    prediction_id: str | None = None
    backup_id: str
    application_id: str | None = None
    model_id: str | None = None
    model_version: str | None = None
    feature_schema_version: str | None = None
    prediction_status: PredictionStatus
    status_detail: str | None = None
    failure_probability: float | None = Field(
        default=None,
        description="Null unless prediction_status is AVAILABLE. No default is "
        "substituted when a prediction cannot be made.",
    )
    risk_level: RiskLevel = "UNKNOWN"
    uncertainty_score: float | None = None
    ensemble_mean: float | None = None
    ensemble_std: float | None = None
    ambiguity: float | None = None
    input_quality_flags: list[str] = Field(default_factory=list)
    risk_indicators: list[RiskIndicatorOut] = Field(default_factory=list)
    uncertainty_note: str | None = None
    inference_duration_ms: int | None = None
    predicted_at: str | None = None


class BackupPredictionsOut(BaseModel):
    backup_id: str
    latest: PredictionOut | None = None
    history: list[PredictionOut] = Field(default_factory=list)
    empty_state_message: str | None = None


class PredictionFeedOut(BaseModel):
    predictions: list[PredictionOut]
    count: int
    risk_distribution: dict[str, int]
    note: str


__all__ = [
    "BackupPredictionsOut",
    "HeadlineMetricsOut",
    "MLStatusOut",
    "ModelComparisonOut",
    "ModelDetailOut",
    "ModelListOut",
    "ModelMetricsOut",
    "ModelSummaryOut",
    "PredictionFeedOut",
    "PredictionOut",
    "RiskIndicatorOut",
    "RiskThresholdsOut",
]
