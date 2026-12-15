"""Training configuration and risk banding.

Every number that affects a trained model lives here or in a JSON config
file, and the whole resolved configuration is written into the model's
metadata. A result that cannot be reproduced from its recorded
configuration is not a research result.
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from app.config import get_settings
from app.models.enums import (
    CALIBRATION_ISOTONIC,
    CALIBRATION_METHODS,
    CALIBRATION_SIGMOID,
    RISK_CRITICAL,
    RISK_HIGH,
    RISK_LOW,
    RISK_MEDIUM,
    RISK_UNKNOWN,
)

# Bumped when the meaning of a training configuration field changes.
TRAINING_CONFIG_VERSION = 1

# Metrics a model may be selected on. Accuracy is deliberately absent: a
# model that predicts "recoverable" for everything scores well on accuracy
# on an imbalanced dataset while finding none of the failures this project
# exists to find.
SELECTION_METRICS = (
    "average_precision",
    "recall",
    "f1",
    "balanced_accuracy",
    "roc_auc",
)
DEFAULT_SELECTION_METRIC = "average_precision"


class ConfigError(ValueError):
    """Raised when a training configuration cannot be used as written."""


@dataclass(frozen=True)
class LogisticRegressionConfig:
    """Baseline configuration.

    ``class_weight="balanced"`` by default: restore failures are the rare
    class and the minority class is the one that matters.
    """

    penalty: str = "l2"
    C: float = 1.0
    class_weight: str | None = "balanced"
    max_iter: int = 2000
    solver: str = "lbfgs"

    def estimator_kwargs(self, seed: int) -> dict[str, Any]:
        return {
            "penalty": self.penalty,
            "C": self.C,
            "class_weight": self.class_weight,
            "max_iter": self.max_iter,
            "solver": self.solver,
            "random_state": seed,
        }


@dataclass(frozen=True)
class RandomForestConfig:
    """Candidate configuration.

    Depth and leaf size are bounded by default. A research dataset of a few
    hundred rows over a few dozen workload groups will happily let an
    unbounded forest memorise its groups.
    """

    n_estimators: int = 300
    max_depth: int | None = 8
    min_samples_split: int = 4
    min_samples_leaf: int = 2
    max_features: str | float | None = "sqrt"
    class_weight: str | None = "balanced_subsample"
    n_jobs: int = 1

    def estimator_kwargs(self, seed: int) -> dict[str, Any]:
        return {
            "n_estimators": self.n_estimators,
            "max_depth": self.max_depth,
            "min_samples_split": self.min_samples_split,
            "min_samples_leaf": self.min_samples_leaf,
            "max_features": self.max_features,
            "class_weight": self.class_weight,
            "n_jobs": self.n_jobs,
            "random_state": seed,
        }


@dataclass(frozen=True)
class UncertaintyConfig:
    """Grouped bootstrap ensemble settings."""

    enabled: bool = True
    ensemble_size: int = 7
    # Resampling is over workload groups, not rows. Resampling rows would
    # split a workload lineage across the in-bag and out-of-bag sets and
    # understate disagreement.
    group_bootstrap: bool = True
    # Disagreement is divided by this before clipping to [0, 1]. 0.5 is the
    # largest standard deviation a set of probabilities in [0, 1] can have.
    normalisation_divisor: float = 0.5


@dataclass(frozen=True)
class CalibrationConfig:
    method: str = CALIBRATION_SIGMOID
    # Isotonic needs far more data than sigmoid before it stops overfitting.
    min_rows_for_isotonic: int = 200


@dataclass(frozen=True)
class TrainingConfig:
    """The complete, reproducible description of one training run."""

    dataset_version: str
    seed: int = 42
    model_name: str = "restore-failure-risk"
    model_version: str | None = None
    selection_metric: str = DEFAULT_SELECTION_METRIC
    include_policy_features: bool = False
    logistic_regression: LogisticRegressionConfig = field(
        default_factory=LogisticRegressionConfig
    )
    random_forest: RandomForestConfig = field(default_factory=RandomForestConfig)
    calibration: CalibrationConfig = field(default_factory=CalibrationConfig)
    uncertainty: UncertaintyConfig = field(default_factory=UncertaintyConfig)
    config_version: int = TRAINING_CONFIG_VERSION
    notes: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), sort_keys=True, default=str)


def _section(payload: dict[str, Any], key: str) -> dict[str, Any]:
    value = payload.get(key) or {}
    if not isinstance(value, dict):
        raise ConfigError(f"'{key}' must be an object")
    return value


def _unknown(section: str, payload: dict[str, Any], allowed: set[str]) -> None:
    extra = sorted(set(payload) - allowed)
    if extra:
        raise ConfigError(f"unknown {section} option(s): {extra}")


def parse_training_config(payload: dict[str, Any]) -> TrainingConfig:
    """Build a validated configuration from a JSON document.

    Unknown keys are refused rather than ignored. A typo in a
    hyperparameter name that silently left the default in place would make
    a recorded configuration a lie.
    """
    if not isinstance(payload, dict):
        raise ConfigError("the training configuration must be a JSON object")

    allowed_top = {
        "dataset_version",
        "seed",
        "model_name",
        "model_version",
        "selection_metric",
        "include_policy_features",
        "logistic_regression",
        "random_forest",
        "calibration",
        "uncertainty",
        "config_version",
        "notes",
    }
    _unknown("configuration", payload, allowed_top)

    version = payload.get("config_version", TRAINING_CONFIG_VERSION)
    if version != TRAINING_CONFIG_VERSION:
        raise ConfigError(
            f"'config_version' must be {TRAINING_CONFIG_VERSION}, got {version!r}"
        )

    dataset_version = payload.get("dataset_version")
    if not isinstance(dataset_version, str) or not dataset_version.strip():
        raise ConfigError("'dataset_version' is required and must be a non-empty string")

    seed = payload.get("seed", 42)
    if not isinstance(seed, int) or isinstance(seed, bool) or seed < 0:
        raise ConfigError("'seed' must be a non-negative integer")

    metric = payload.get("selection_metric", DEFAULT_SELECTION_METRIC)
    if metric not in SELECTION_METRICS:
        raise ConfigError(f"'selection_metric' must be one of {list(SELECTION_METRICS)}")

    lr_raw = _section(payload, "logistic_regression")
    _unknown(
        "logistic_regression",
        lr_raw,
        {"penalty", "C", "class_weight", "max_iter", "solver"},
    )
    rf_raw = _section(payload, "random_forest")
    _unknown(
        "random_forest",
        rf_raw,
        {
            "n_estimators",
            "max_depth",
            "min_samples_split",
            "min_samples_leaf",
            "max_features",
            "class_weight",
            "n_jobs",
        },
    )
    cal_raw = _section(payload, "calibration")
    _unknown("calibration", cal_raw, {"method", "min_rows_for_isotonic"})
    unc_raw = _section(payload, "uncertainty")
    _unknown(
        "uncertainty",
        unc_raw,
        {"enabled", "ensemble_size", "group_bootstrap", "normalisation_divisor"},
    )

    method = cal_raw.get("method", CALIBRATION_SIGMOID)
    if method not in CALIBRATION_METHODS:
        raise ConfigError(f"'calibration.method' must be one of {list(CALIBRATION_METHODS)}")

    ensemble_size = unc_raw.get("ensemble_size", UncertaintyConfig.ensemble_size)
    if not isinstance(ensemble_size, int) or isinstance(ensemble_size, bool):
        raise ConfigError("'uncertainty.ensemble_size' must be an integer")
    if unc_raw.get("enabled", True) and not 2 <= ensemble_size <= 50:
        raise ConfigError(
            "'uncertainty.ensemble_size' must be between 2 and 50; a disagreement "
            "measure over fewer than two models is not a measure of anything"
        )

    rf_estimators = rf_raw.get("n_estimators", RandomForestConfig.n_estimators)
    if not isinstance(rf_estimators, int) or not 1 <= rf_estimators <= 2000:
        raise ConfigError("'random_forest.n_estimators' must be between 1 and 2000")

    return TrainingConfig(
        dataset_version=dataset_version.strip(),
        seed=seed,
        model_name=str(payload.get("model_name") or "restore-failure-risk"),
        model_version=payload.get("model_version"),
        selection_metric=metric,
        include_policy_features=bool(payload.get("include_policy_features", False)),
        logistic_regression=LogisticRegressionConfig(**lr_raw),
        random_forest=RandomForestConfig(**rf_raw),
        calibration=CalibrationConfig(**cal_raw),
        uncertainty=UncertaintyConfig(**unc_raw),
        notes=payload.get("notes"),
    )


def load_training_config(path: str | Path) -> TrainingConfig:
    document = json.loads(Path(path).read_text(encoding="utf-8"))
    return parse_training_config(document)


def choose_calibration_method(configured: str, calibration_rows: int) -> tuple[str, str]:
    """Pick a calibration method the available data can support.

    Isotonic regression is flexible enough to fit the noise in a small
    calibration set, so it is downgraded rather than attempted. The reason
    is returned and recorded.
    """
    config = CalibrationConfig()
    if configured == CALIBRATION_ISOTONIC and calibration_rows < config.min_rows_for_isotonic:
        return (
            CALIBRATION_SIGMOID,
            f"isotonic calibration was requested but only {calibration_rows} "
            f"calibration row(s) are available (minimum {config.min_rows_for_isotonic}); "
            "sigmoid was used instead",
        )
    return configured, ""


# ---------------------------------------------------------------------------
# Risk banding
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RiskThresholds:
    medium: float
    high: float
    critical: float
    # True until thresholds have been chosen from validation evidence on a
    # real dataset. Surfaced through the API so nobody mistakes a default
    # for a tuned decision boundary.
    provisional: bool = True

    def as_dict(self) -> dict[str, Any]:
        return {
            "medium": self.medium,
            "high": self.high,
            "critical": self.critical,
            "provisional": self.provisional,
        }


def risk_thresholds() -> RiskThresholds:
    settings = get_settings()
    thresholds = RiskThresholds(
        medium=settings.ml_risk_threshold_medium,
        high=settings.ml_risk_threshold_high,
        critical=settings.ml_risk_threshold_critical,
    )
    if not thresholds.medium <= thresholds.high <= thresholds.critical:
        raise ConfigError(
            "risk thresholds must ascend: medium <= high <= critical, got "
            f"{thresholds.medium}, {thresholds.high}, {thresholds.critical}"
        )
    return thresholds


def risk_level(probability: float | None, thresholds: RiskThresholds | None = None) -> str:
    """Band a probability. An absent probability is UNKNOWN, never LOW."""
    if probability is None:
        return RISK_UNKNOWN
    bands = thresholds or risk_thresholds()
    if probability >= bands.critical:
        return RISK_CRITICAL
    if probability >= bands.high:
        return RISK_HIGH
    if probability >= bands.medium:
        return RISK_MEDIUM
    return RISK_LOW


# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------


def models_root() -> Path:
    """The only directory from which a model artifact is ever loaded."""
    return Path(get_settings().ml_models_dir)


def training_limits() -> dict[str, int]:
    settings = get_settings()
    return {
        "min_training_rows": settings.ml_min_training_rows,
        "min_training_groups": settings.ml_min_training_groups,
        "min_positive_rows": settings.ml_min_positive_rows,
    }


__all__ = [
    "CalibrationConfig",
    "ConfigError",
    "DEFAULT_SELECTION_METRIC",
    "LogisticRegressionConfig",
    "RandomForestConfig",
    "RiskThresholds",
    "SELECTION_METRICS",
    "TRAINING_CONFIG_VERSION",
    "TrainingConfig",
    "UncertaintyConfig",
    "choose_calibration_method",
    "load_training_config",
    "models_root",
    "parse_training_config",
    "risk_level",
    "risk_thresholds",
    "training_limits",
]
