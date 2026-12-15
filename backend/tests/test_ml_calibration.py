"""Probability calibration.

Calibration is fitted on the validation split, never on training data
that the base model has already seen and never on the held-out test
split. When the data cannot support it, the uncalibrated model is
returned with a stated reason rather than a calibrator fitted on too
little to mean anything.
"""
from __future__ import annotations

import random

import pandas as pd
from sklearn.ensemble import RandomForestClassifier
from sklearn.linear_model import LogisticRegression

from app.ml.calibration import MIN_CALIBRATION_ROWS, calibrate
from app.ml.config import CalibrationConfig, choose_calibration_method
from app.models.enums import CALIBRATION_ISOTONIC, CALIBRATION_NONE, CALIBRATION_SIGMOID


def _fitted_model(rows: int = 200, seed: int = 4):
    rng = random.Random(seed)
    frame = pd.DataFrame({"x": [rng.uniform(0, 10) for _ in range(rows)]})
    labels = [1 if value + rng.uniform(-1, 1) > 5 else 0 for value in frame["x"]]
    model = LogisticRegression(max_iter=500).fit(frame, labels)
    return model, frame, labels


# ---------------------------------------------------------------------------
# Method selection
# ---------------------------------------------------------------------------


def test_isotonic_is_downgraded_on_a_small_calibration_set():
    """Isotonic regression would fit the noise in a few dozen rows."""
    method, reason = choose_calibration_method(CALIBRATION_ISOTONIC, 40)
    assert method == CALIBRATION_SIGMOID
    assert reason


def test_isotonic_is_kept_when_there_is_enough_data():
    method, _ = choose_calibration_method(CALIBRATION_ISOTONIC, 5000)
    assert method == CALIBRATION_ISOTONIC


def test_sigmoid_is_left_alone():
    method, _ = choose_calibration_method(CALIBRATION_SIGMOID, 100)
    assert method == CALIBRATION_SIGMOID


def test_none_stays_none():
    method, _ = choose_calibration_method(CALIBRATION_NONE, 10_000)
    assert method == CALIBRATION_NONE


# ---------------------------------------------------------------------------
# Fitting
# ---------------------------------------------------------------------------


def test_calibration_is_applied_and_still_predicts_probabilities():
    model, frame, labels = _fitted_model()
    outcome = calibrate(
        estimator=model, frame=frame, labels=labels, config=CalibrationConfig()
    )
    assert outcome.applied is True
    probabilities = outcome.estimator.predict_proba(frame)[:, 1]
    assert all(0.0 <= value <= 1.0 for value in probabilities)


def test_calibration_does_not_refit_the_base_model():
    """The base model's own coefficients must survive calibration."""
    model, frame, labels = _fitted_model()
    before = model.coef_.copy()
    calibrate(estimator=model, frame=frame, labels=labels, config=CalibrationConfig())
    assert (model.coef_ == before).all()


def test_too_few_rows_returns_the_uncalibrated_model():
    model, frame, labels = _fitted_model(rows=MIN_CALIBRATION_ROWS - 1)
    outcome = calibrate(
        estimator=model, frame=frame, labels=labels, config=CalibrationConfig()
    )
    assert outcome.applied is False
    assert outcome.estimator is model
    assert "row" in outcome.reason.lower()


def test_single_class_validation_returns_the_uncalibrated_model():
    model, frame, _ = _fitted_model()
    outcome = calibrate(
        estimator=model,
        frame=frame,
        labels=[0] * len(frame),
        config=CalibrationConfig(),
    )
    assert outcome.applied is False
    assert outcome.estimator is model


def test_disabled_calibration_is_reported_not_silently_skipped():
    model, frame, labels = _fitted_model()
    outcome = calibrate(
        estimator=model,
        frame=frame,
        labels=labels,
        config=CalibrationConfig(method=CALIBRATION_NONE),
    )
    assert outcome.applied is False
    assert outcome.method == CALIBRATION_NONE
    assert outcome.reason


def test_outcome_records_brier_before_and_after():
    model, frame, labels = _fitted_model()
    outcome = calibrate(
        estimator=model, frame=frame, labels=labels, config=CalibrationConfig()
    )
    assert outcome.before is not None
    assert outcome.after is not None


def test_outcome_states_the_comparison_is_not_evidence():
    """Measured on the same rows the calibrator was fitted on."""
    model, frame, labels = _fitted_model()
    outcome = calibrate(
        estimator=model, frame=frame, labels=labels, config=CalibrationConfig()
    )
    text = " ".join(str(value) for value in outcome.as_dict().values()).lower()
    assert "not evidence" in text or "in-sample" in text


def test_outcome_says_the_test_split_was_untouched():
    model, frame, labels = _fitted_model()
    outcome = calibrate(
        estimator=model, frame=frame, labels=labels, config=CalibrationConfig()
    )
    text = " ".join(str(value) for value in outcome.as_dict().values()).lower()
    assert "test" in text


def test_random_forest_can_also_be_calibrated():
    rng = random.Random(8)
    frame = pd.DataFrame({"x": [rng.uniform(0, 10) for _ in range(200)]})
    labels = [1 if value > 5 else 0 for value in frame["x"]]
    model = RandomForestClassifier(n_estimators=20, random_state=1).fit(frame, labels)
    outcome = calibrate(
        estimator=model, frame=frame, labels=labels, config=CalibrationConfig()
    )
    assert outcome.applied is True
    assert outcome.estimator.predict_proba(frame).shape == (200, 2)


def test_as_dict_is_json_friendly():
    model, frame, labels = _fitted_model()
    outcome = calibrate(
        estimator=model, frame=frame, labels=labels, config=CalibrationConfig()
    )
    payload = outcome.as_dict()
    assert payload["method"] == CALIBRATION_SIGMOID
    assert isinstance(payload["applied"], bool)
    assert "estimator" not in payload
