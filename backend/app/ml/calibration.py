"""Probability calibration.

A model that ranks backups well can still be badly wrong about the
numbers it prints. "0.78" has to mean something close to "78 of every 100
backups like this one fail to restore", because the future scheduler will
spend a verification budget on the strength of it.

Calibration is fitted on the **validation split**, which the base model
never saw. That split is group-disjoint from training by construction, so
the calibrator is not learning to correct errors on rows the model has
memorised. The held-out test split stays untouched.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Sequence

import pandas as pd
from sklearn.calibration import CalibratedClassifierCV

from app.ml import evaluation
from app.ml.config import CalibrationConfig, choose_calibration_method
from app.models.enums import CALIBRATION_NONE

logger = logging.getLogger("control_plane.ml.calibration")

try:  # scikit-learn >= 1.6
    from sklearn.frozen import FrozenEstimator

    _HAS_FROZEN = True
except ImportError:  # pragma: no cover - older scikit-learn
    FrozenEstimator = None  # type: ignore[assignment]
    _HAS_FROZEN = False

# Below this, a calibrator is fitting noise. Sigmoid has two parameters;
# twenty rows with both classes present is already thin.
MIN_CALIBRATION_ROWS = 20


@dataclass
class CalibrationOutcome:
    """The calibrated estimator, if one was fitted, and the evidence."""

    method: str
    estimator: Any | None = None
    applied: bool = False
    reason: str = ""
    before: dict[str, Any] = field(default_factory=dict)
    after: dict[str, Any] = field(default_factory=dict)
    improved: bool | None = None
    # Grouped out-of-fold estimate: each validation group is scored by a
    # calibrator that never saw it. None when the data cannot support it.
    cross_fitted: dict[str, Any] | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "method": self.method,
            "applied": self.applied,
            "reason": self.reason,
            "uncalibrated": self.before,
            "calibrated": self.after,
            "calibrated_in_sample": True,
            "cross_fitted": self.cross_fitted,
            "improved_brier_score": self.improved,
            "fitted_on": "validation split" if self.applied else None,
            "note": (
                "Calibration is fitted on the validation split, which is "
                "group-disjoint from training. The 'calibrated' figures are "
                "in-sample; 'cross_fitted' scores each validation workload group "
                "with a calibrator fitted on the other groups, which is the "
                "independent validation-side estimate. The held-out test split is "
                "not used for calibration or for model selection, and its "
                "calibration metrics remain the final estimate."
            ),
        }


def _calibration_metrics(
    labels: Sequence[int], probabilities: Sequence[float]
) -> dict[str, Any]:
    metrics = evaluation.evaluate(
        partition="validation", labels=labels, probabilities=probabilities
    )
    return {
        "brier_score": metrics.calibration["brier_score"],
        "log_loss": metrics.calibration["log_loss"],
        "expected_calibration_error": metrics.calibration["expected_calibration_error"],
        "curve": metrics.calibration["curve"],
        "mean_predicted_probability": metrics.calibration["mean_predicted_probability"],
        "observed_failure_rate": metrics.calibration["observed_failure_rate"],
    }


def _freeze(estimator: Any) -> Any:
    """Wrap a fitted estimator so the calibrator will not refit it."""
    if _HAS_FROZEN:
        return FrozenEstimator(estimator)
    return estimator  # pragma: no cover - older scikit-learn uses cv="prefit"


MAX_CROSS_FIT_FOLDS = 5
MIN_CROSS_FIT_GROUPS = 3


def cross_fitted_estimate(
    *,
    estimator: Any,
    frame: pd.DataFrame,
    labels: Sequence[int],
    groups: Sequence[str] | None,
    method: str,
) -> dict[str, Any] | None:
    """Grouped out-of-fold calibration quality on the validation split.

    Validation groups are split into folds; each fold is scored by a
    calibrator fitted on the remaining folds, with the base model frozen.
    The deployed calibrator is unchanged. Returns None, with no number
    invented, when there are too few groups or a training fold is
    single-class.
    """
    if groups is None or len(groups) != len(labels):
        return None
    distinct = sorted(set(groups))
    if len(distinct) < MIN_CROSS_FIT_GROUPS:
        return None
    folds = min(MAX_CROSS_FIT_FOLDS, len(distinct))
    assignment = {group: index % folds for index, group in enumerate(distinct)}
    labels = [int(v) for v in labels]
    out_of_fold: list[float | None] = [None] * len(labels)
    for fold in range(folds):
        held = [i for i, g in enumerate(groups) if assignment[g] == fold]
        fit = [i for i, g in enumerate(groups) if assignment[g] != fold]
        fit_labels = [labels[i] for i in fit]
        if not held or len(set(fit_labels)) < 2:
            return None
        try:
            calibrator = CalibratedClassifierCV(
                estimator=_freeze(estimator),
                method=method.lower(),
                **({} if _HAS_FROZEN else {"cv": "prefit"}),
            )
            calibrator.fit(frame.iloc[fit], fit_labels)
            scores = calibrator.predict_proba(frame.iloc[held])[:, 1]
        except Exception:  # noqa: BLE001 - an estimate that cannot be made is absent
            return None
        for position, index in enumerate(held):
            out_of_fold[index] = float(scores[position])
    if any(value is None for value in out_of_fold):
        return None
    metrics = _calibration_metrics(labels, [float(v) for v in out_of_fold])
    metrics.update({"folds": folds, "groups": len(distinct)})
    return metrics


def calibrate(
    *,
    estimator: Any,
    frame: pd.DataFrame,
    labels: Sequence[int],
    config: CalibrationConfig,
    groups: Sequence[str] | None = None,
) -> CalibrationOutcome:
    """Calibrate a fitted estimator on held-out validation data.

    Returns the uncalibrated model unchanged when the data cannot support
    calibration. Reporting that honestly is better than shipping a
    calibrator fitted on a dozen rows and calling the output reliable.
    """
    labels = [int(value) for value in labels]
    before = _calibration_metrics(labels, estimator.predict_proba(frame)[:, 1])

    if config.method == CALIBRATION_NONE:
        return CalibrationOutcome(
            method=CALIBRATION_NONE,
            estimator=estimator,
            applied=False,
            reason="calibration was disabled in the configuration",
            before=before,
            after=before,
        )

    if len(labels) < MIN_CALIBRATION_ROWS:
        return CalibrationOutcome(
            method=CALIBRATION_NONE,
            estimator=estimator,
            applied=False,
            reason=(
                f"the validation split has {len(labels)} row(s); at least "
                f"{MIN_CALIBRATION_ROWS} are needed before a calibrator is more "
                "than a curve through noise"
            ),
            before=before,
            after=before,
        )

    if len(set(labels)) < 2:
        return CalibrationOutcome(
            method=CALIBRATION_NONE,
            estimator=estimator,
            applied=False,
            reason="the validation split contains a single class",
            before=before,
            after=before,
        )

    method, downgrade_note = choose_calibration_method(config.method, len(labels))

    try:
        calibrator = CalibratedClassifierCV(
            estimator=_freeze(estimator),
            method=method.lower(),
            **({} if _HAS_FROZEN else {"cv": "prefit"}),
        )
        calibrator.fit(frame, labels)
    except Exception as exc:  # noqa: BLE001 - reported, never silently ignored
        logger.warning(
            "Calibration failed; keeping uncalibrated probabilities",
            extra={"context": {"method": method, "error": type(exc).__name__}},
        )
        return CalibrationOutcome(
            method=CALIBRATION_NONE,
            estimator=estimator,
            applied=False,
            reason=f"calibration failed ({type(exc).__name__}); probabilities are uncalibrated",
            before=before,
            after=before,
        )

    after = _calibration_metrics(labels, calibrator.predict_proba(frame)[:, 1])
    improved = None
    if before["brier_score"] is not None and after["brier_score"] is not None:
        improved = after["brier_score"] < before["brier_score"]

    reason = downgrade_note or f"{method.lower()} calibration fitted on the validation split"
    if improved is False:
        # Kept anyway: the comparison is measured on the same rows the
        # calibrator was fitted on, so it is not evidence either way. The
        # honest reading is published rather than used to pick a winner.
        reason += (
            ". The Brier score did not improve on the calibration data itself, "
            "which is measured in-sample and is not evidence that calibration "
            "helped or hurt; read the test-split calibration metrics instead"
        )

    return CalibrationOutcome(
        method=method,
        estimator=calibrator,
        applied=True,
        reason=reason,
        before=before,
        after=after,
        improved=improved,
        cross_fitted=cross_fitted_estimate(
            estimator=estimator, frame=frame, labels=labels, groups=groups, method=method
        ),
    )


__all__ = ["CalibrationOutcome", "MIN_CALIBRATION_ROWS", "calibrate"]
