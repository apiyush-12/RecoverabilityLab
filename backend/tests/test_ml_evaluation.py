"""Evaluation metrics.

These tests pin down two things: the arithmetic, and the refusal to
invent a number. A metric that is undefined for the given data is None,
not zero, because a zero would be read as a measured result.
"""
from __future__ import annotations

import pytest

from app.ml.evaluation import (
    DEFAULT_THRESHOLD,
    calibration_curve_points,
    compare,
    evaluate,
    expected_calibration_error,
    precision_at_k,
    recall_at_k,
    uncertainty_error_profile,
)


def test_perfect_separation_scores_perfectly():
    labels = [0, 0, 1, 1]
    scores = [0.01, 0.02, 0.98, 0.99]
    metrics = evaluate(partition="test", labels=labels, probabilities=scores)
    assert metrics.classification["recall"] == 1.0
    assert metrics.classification["precision"] == 1.0
    assert metrics.ranking["roc_auc"] == 1.0
    assert metrics.confusion["false_negative"] == 0


def test_confusion_matrix_counts():
    labels = [1, 1, 0, 0]
    scores = [0.9, 0.1, 0.9, 0.1]
    metrics = evaluate(partition="test", labels=labels, probabilities=scores)
    assert metrics.confusion == {
        "true_positive": 1,
        "false_negative": 1,
        "false_positive": 1,
        "true_negative": 1,
    }


def test_sample_counts_are_recorded():
    metrics = evaluate(
        partition="validation", labels=[1, 0, 0], probabilities=[0.9, 0.2, 0.1]
    )
    assert metrics.partition == "validation"
    assert metrics.sample_count == 3
    assert metrics.positive_count == 1
    assert metrics.negative_count == 2


def test_ranking_metrics_are_none_for_a_single_class():
    """ROC-AUC is undefined without both classes. None, not 0.0."""
    metrics = evaluate(
        partition="validation", labels=[0, 0, 0], probabilities=[0.1, 0.2, 0.3]
    )
    assert metrics.ranking["roc_auc"] is None
    assert metrics.notes


def test_empty_partition_returns_nulls_not_zeros():
    metrics = evaluate(partition="test", labels=[], probabilities=[])
    assert metrics.sample_count == 0
    assert metrics.ranking.get("roc_auc") is None
    assert metrics.calibration.get("brier_score") is None


def test_threshold_is_recorded_and_applied():
    labels = [1, 1, 0]
    scores = [0.4, 0.6, 0.45]
    strict = evaluate(
        partition="test", labels=labels, probabilities=scores, threshold=0.5
    )
    loose = evaluate(
        partition="test", labels=labels, probabilities=scores, threshold=0.3
    )
    assert strict.threshold == 0.5
    assert loose.classification["recall"] > strict.classification["recall"]


def test_default_threshold_is_a_half():
    assert DEFAULT_THRESHOLD == 0.5


def test_precision_at_k():
    labels = [1, 1, 0, 0, 0]
    scores = [0.9, 0.8, 0.7, 0.2, 0.1]
    assert precision_at_k(labels, scores, 2) == 1.0
    assert precision_at_k(labels, scores, 4) == 0.5


def test_recall_at_k():
    labels = [1, 1, 0, 0]
    scores = [0.9, 0.1, 0.8, 0.2]
    assert recall_at_k(labels, scores, 2) == 0.5


def test_precision_at_k_is_none_when_k_exceeds_the_sample():
    assert precision_at_k([1, 0], [0.9, 0.1], 10) is None


def test_expected_calibration_error_is_zero_for_perfect_calibration():
    labels = [0] * 50 + [1] * 50
    scores = [0.0] * 50 + [1.0] * 50
    assert expected_calibration_error(labels, scores, 10) == pytest.approx(
        0.0, abs=1e-9
    )


def test_expected_calibration_error_detects_overconfidence():
    # Every prediction says 0.9 while only half the cases are positive.
    labels = [0] * 50 + [1] * 50
    scores = [0.9] * 100
    assert expected_calibration_error(labels, scores, 10) == pytest.approx(
        0.4, abs=0.01
    )


def test_calibration_curve_points_are_bounded():
    labels = [0, 1] * 20
    scores = [i / 40 for i in range(40)]
    points = calibration_curve_points(labels, scores, 5)
    assert points
    for point in points:
        assert 0.0 <= point["mean_predicted"] <= 1.0
        assert 0.0 <= point["observed_rate"] <= 1.0


def test_brier_score_is_reported():
    metrics = evaluate(partition="test", labels=[1, 0], probabilities=[1.0, 0.0])
    assert metrics.calibration["brier_score"] == pytest.approx(0.0)


def test_compare_puts_candidates_side_by_side():
    a = evaluate(
        partition="validation",
        labels=[1, 0, 1, 0],
        probabilities=[0.9, 0.1, 0.8, 0.2],
    )
    b = evaluate(
        partition="validation",
        labels=[1, 0, 1, 0],
        probabilities=[0.4, 0.6, 0.3, 0.7],
    )
    table = compare({"good": a, "bad": b}, "average_precision")
    assert len(table) == 2
    names = {row["model"] for row in table}
    assert names == {"good", "bad"}


def test_uncertainty_profile_bands_the_predictions():
    labels = [1, 0, 1, 0, 1, 0, 1, 0]
    scores = [0.9, 0.1, 0.8, 0.2, 0.55, 0.45, 0.6, 0.4]
    uncertainties = [0.01, 0.02, 0.03, 0.04, 0.8, 0.85, 0.9, 0.95]
    profile = uncertainty_error_profile(labels, scores, uncertainties)
    assert profile["bands"]
    assert "error_rate_rises_with_uncertainty" in profile


def test_uncertainty_profile_states_it_is_not_a_confidence_interval():
    profile = uncertainty_error_profile([1, 0], [0.9, 0.1], [0.1, 0.2])
    text = " ".join(str(value) for value in profile.values()).lower()
    assert "confidence interval" in text


def test_accuracy_is_reported_but_not_alone():
    """Accuracy is present for completeness, beside the metrics that matter."""
    metrics = evaluate(
        partition="test", labels=[1] + [0] * 99, probabilities=[0.1] * 100
    )
    assert metrics.classification["accuracy"] == pytest.approx(0.99)
    assert metrics.classification["recall"] == 0.0
