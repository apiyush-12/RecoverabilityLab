"""Metrics.

Restore failure is the positive class throughout: label 1 means recovery
was attempted and confirmed to fail.

Every metric that is undefined on the data it was given returns ``None``
rather than a number. ROC-AUC on a single-class set, precision with no
predicted positives, a calibration curve over four rows: these have no
value, and substituting 0.0 would put a figure in a report that looks like
a measurement and is not one.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Sequence

import numpy as np
from sklearn.metrics import (
    average_precision_score,
    balanced_accuracy_score,
    brier_score_loss,
    confusion_matrix,
    f1_score,
    log_loss,
    precision_score,
    recall_score,
    roc_auc_score,
)

# Budget sizes for the ranking metrics. The future scheduler verifies a
# limited number of candidates, so "how many failures are in the top k"
# is the question that matters operationally.
DEFAULT_K_VALUES = (5, 10, 20)
# Bins for the calibration curve. Reduced automatically on small sets.
DEFAULT_CALIBRATION_BINS = 10
DEFAULT_THRESHOLD = 0.5


@dataclass
class MetricSet:
    """Metrics for one model on one partition."""

    partition: str
    sample_count: int = 0
    positive_count: int = 0
    negative_count: int = 0
    threshold: float = DEFAULT_THRESHOLD
    classification: dict[str, float | None] = field(default_factory=dict)
    confusion: dict[str, int] = field(default_factory=dict)
    ranking: dict[str, float | None] = field(default_factory=dict)
    calibration: dict[str, Any] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "partition": self.partition,
            "sample_count": self.sample_count,
            "positive_count": self.positive_count,
            "negative_count": self.negative_count,
            "threshold": self.threshold,
            "classification": self.classification,
            "confusion_matrix": self.confusion,
            "ranking": self.ranking,
            "calibration": self.calibration,
            "notes": self.notes,
        }

    def score(self, metric: str) -> float | None:
        for group in (self.ranking, self.classification):
            if metric in group:
                return group[metric]
        return None


def _both_classes(labels: Sequence[int]) -> bool:
    unique = set(int(value) for value in labels)
    return {0, 1} <= unique


def precision_at_k(
    labels: Sequence[int], probabilities: Sequence[float], k: int
) -> float | None:
    """Share of the k highest-risk backups that really were unrecoverable."""
    if k <= 0 or k > len(labels):
        return None
    order = np.argsort(np.asarray(probabilities, dtype=float))[::-1][:k]
    selected = np.asarray(labels, dtype=int)[order]
    return float(selected.sum() / k)


def recall_at_k(
    labels: Sequence[int], probabilities: Sequence[float], k: int
) -> float | None:
    """Share of all unrecoverable backups found within a budget of k."""
    total_positive = int(np.asarray(labels, dtype=int).sum())
    if k <= 0 or k > len(labels) or total_positive == 0:
        return None
    order = np.argsort(np.asarray(probabilities, dtype=float))[::-1][:k]
    selected = np.asarray(labels, dtype=int)[order]
    return float(selected.sum() / total_positive)


def expected_calibration_error(
    labels: Sequence[int], probabilities: Sequence[float], bins: int
) -> float | None:
    """Weighted mean gap between predicted probability and observed rate."""
    if len(labels) < bins or bins < 2:
        return None
    y = np.asarray(labels, dtype=float)
    p = np.asarray(probabilities, dtype=float)
    edges = np.linspace(0.0, 1.0, bins + 1)
    total = 0.0
    for index in range(bins):
        lower, upper = edges[index], edges[index + 1]
        mask = (p > lower) & (p <= upper) if index else (p >= lower) & (p <= upper)
        count = int(mask.sum())
        if count == 0:
            continue
        total += (count / len(y)) * abs(float(p[mask].mean()) - float(y[mask].mean()))
    return round(total, 6)


def calibration_curve_points(
    labels: Sequence[int], probabilities: Sequence[float], bins: int
) -> list[dict[str, Any]]:
    """Reliability-diagram points. Empty bins are omitted, not zero-filled."""
    if not labels:
        return []
    y = np.asarray(labels, dtype=float)
    p = np.asarray(probabilities, dtype=float)
    edges = np.linspace(0.0, 1.0, bins + 1)
    points: list[dict[str, Any]] = []
    for index in range(bins):
        lower, upper = edges[index], edges[index + 1]
        mask = (p > lower) & (p <= upper) if index else (p >= lower) & (p <= upper)
        count = int(mask.sum())
        if count == 0:
            continue
        points.append(
            {
                "bin_lower": round(float(lower), 4),
                "bin_upper": round(float(upper), 4),
                "mean_predicted": round(float(p[mask].mean()), 6),
                "observed_rate": round(float(y[mask].mean()), 6),
                "count": count,
            }
        )
    return points


def _round(value: float | None, digits: int = 6) -> float | None:
    if value is None:
        return None
    if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
        return None
    return round(float(value), digits)


def evaluate(
    *,
    partition: str,
    labels: Sequence[int],
    probabilities: Sequence[float],
    threshold: float = DEFAULT_THRESHOLD,
    k_values: Sequence[int] = DEFAULT_K_VALUES,
    calibration_bins: int = DEFAULT_CALIBRATION_BINS,
) -> MetricSet:
    """Score one set of predictions."""
    labels = [int(value) for value in labels]
    probabilities = [float(value) for value in probabilities]
    if len(labels) != len(probabilities):
        raise ValueError("labels and probabilities must be the same length")

    positives = sum(labels)
    result = MetricSet(
        partition=partition,
        sample_count=len(labels),
        positive_count=positives,
        negative_count=len(labels) - positives,
        threshold=threshold,
    )
    if not labels:
        result.notes.append("no samples in this partition; every metric is undefined")
        return result

    predicted = [1 if value >= threshold else 0 for value in probabilities]
    matrix = confusion_matrix(labels, predicted, labels=[0, 1])
    true_negative, false_positive, false_negative, true_positive = (
        int(matrix[0][0]),
        int(matrix[0][1]),
        int(matrix[1][0]),
        int(matrix[1][1]),
    )
    result.confusion = {
        "true_negative": true_negative,
        "false_positive": false_positive,
        "false_negative": false_negative,
        "true_positive": true_positive,
    }

    accuracy = (true_positive + true_negative) / len(labels)
    has_both = _both_classes(labels)
    predicted_any_positive = (true_positive + false_positive) > 0

    result.classification = {
        # Reported because it is expected, and immediately followed by the
        # metrics that matter on an imbalanced problem.
        "accuracy": _round(accuracy),
        "precision": (
            _round(precision_score(labels, predicted, zero_division=0))
            if predicted_any_positive
            else None
        ),
        "recall": _round(recall_score(labels, predicted, zero_division=0))
        if positives
        else None,
        "f1": (
            _round(f1_score(labels, predicted, zero_division=0))
            if positives and predicted_any_positive
            else None
        ),
        "balanced_accuracy": (
            _round(balanced_accuracy_score(labels, predicted)) if has_both else None
        ),
        "specificity": (
            _round(true_negative / (true_negative + false_positive))
            if (true_negative + false_positive)
            else None
        ),
        "false_positive_rate": (
            _round(false_positive / (true_negative + false_positive))
            if (true_negative + false_positive)
            else None
        ),
    }
    if not predicted_any_positive:
        result.notes.append(
            "the model predicted no positives at this threshold, so precision and "
            "F1 are undefined"
        )
    if not has_both:
        result.notes.append(
            "this partition contains a single class, so ranking metrics, balanced "
            "accuracy and calibration error are undefined"
        )

    result.ranking = {
        "roc_auc": _round(roc_auc_score(labels, probabilities)) if has_both else None,
        "average_precision": (
            _round(average_precision_score(labels, probabilities)) if has_both else None
        ),
        # The base rate: average precision is only meaningful beside it.
        "positive_rate": _round(positives / len(labels)),
    }
    for k in k_values:
        if k <= len(labels):
            result.ranking[f"precision_at_{k}"] = _round(
                precision_at_k(labels, probabilities, k)
            )
            result.ranking[f"recall_at_{k}"] = _round(recall_at_k(labels, probabilities, k))

    bins = min(calibration_bins, max(2, len(labels) // 5))
    result.calibration = {
        "brier_score": _round(brier_score_loss(labels, probabilities)) if has_both else None,
        "log_loss": (
            _round(log_loss(labels, probabilities, labels=[0, 1])) if has_both else None
        ),
        "expected_calibration_error": (
            expected_calibration_error(labels, probabilities, bins) if has_both else None
        ),
        "bins": bins,
        "curve": calibration_curve_points(labels, probabilities, bins) if has_both else [],
        "mean_predicted_probability": _round(float(np.mean(probabilities))),
        "observed_failure_rate": _round(positives / len(labels)),
    }
    return result


def compare(metrics: dict[str, MetricSet], metric: str) -> list[dict[str, Any]]:
    """Rank models by one metric, missing values last."""
    rows = [
        {"model": name, "value": result.score(metric)} for name, result in metrics.items()
    ]
    rows.sort(key=lambda row: (row["value"] is None, -(row["value"] or 0.0)))
    return rows


def uncertainty_error_profile(
    labels: Sequence[int],
    probabilities: Sequence[float],
    uncertainties: Sequence[float],
    *,
    threshold: float = DEFAULT_THRESHOLD,
    buckets: int = 3,
) -> dict[str, Any]:
    """Does the model get things wrong where it says it is unsure?

    Splits predictions into uncertainty bands and reports the error rate in
    each, plus the coverage-versus-error curve obtained by deferring the
    least certain predictions. If the error rate does not rise with
    uncertainty, the uncertainty estimate is not informative, and that is
    the finding.
    """
    if not labels or len(labels) != len(uncertainties):
        return {"available": False, "reason": "no predictions to profile"}

    y = np.asarray(labels, dtype=int)
    p = np.asarray(probabilities, dtype=float)
    u = np.asarray(uncertainties, dtype=float)
    wrong = (p >= threshold).astype(int) != y

    order = np.argsort(u)
    bands: list[dict[str, Any]] = []
    chunks = np.array_split(order, min(buckets, len(order)))
    for index, chunk in enumerate(chunks):
        if chunk.size == 0:
            continue
        bands.append(
            {
                "band": index + 1,
                "uncertainty_min": _round(float(u[chunk].min())),
                "uncertainty_max": _round(float(u[chunk].max())),
                "sample_count": int(chunk.size),
                "error_rate": _round(float(wrong[chunk].mean())),
            }
        )

    coverage: list[dict[str, Any]] = []
    for fraction in (0.5, 0.7, 0.9, 1.0):
        keep = max(1, int(round(len(order) * fraction)))
        subset = order[:keep]
        coverage.append(
            {
                "coverage": fraction,
                "retained": int(keep),
                "error_rate": _round(float(wrong[subset].mean())),
            }
        )

    informative = None
    if len(bands) >= 2:
        first, last = bands[0]["error_rate"], bands[-1]["error_rate"]
        if first is not None and last is not None:
            informative = last > first

    return {
        "available": True,
        "bands": bands,
        "coverage_versus_error": coverage,
        "error_rate_rises_with_uncertainty": informative,
        "note": (
            "Model disagreement, not a confidence interval. Low disagreement does "
            "not mean a prediction is correct."
        ),
    }


__all__ = [
    "DEFAULT_CALIBRATION_BINS",
    "DEFAULT_K_VALUES",
    "DEFAULT_THRESHOLD",
    "MetricSet",
    "calibration_curve_points",
    "compare",
    "evaluate",
    "expected_calibration_error",
    "precision_at_k",
    "recall_at_k",
    "uncertainty_error_profile",
]
