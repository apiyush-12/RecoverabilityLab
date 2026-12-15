"""Phase 7 integration fixes. TEST-ONLY FIXTURE DATA throughout.

Covers the grouped out-of-fold calibration estimate, online-parity replay,
the live-dispatch cost simulation, the experiment report compiler and the
recorded planning duration. No number produced here is a research result.
"""
from __future__ import annotations

import json
from dataclasses import replace
from datetime import timedelta

import numpy as np
import pandas as pd
import pytest
from sklearn.linear_model import LogisticRegression

from app import experiments
from app.config import get_settings
from app.ml.calibration import cross_fitted_estimate
from app.ml.dataset import load_from_directory
from app.scheduling import evaluation, planning
from app.scheduling.evaluation import (
    FEATURES_EXTENDED_OFFLINE,
    FEATURES_ONLINE_PARITY,
    EvaluationConfig,
    Prediction,
    ReplayOutcome,
    build_replay,
    read_observed_costs,
    simulate_dispatch,
)
from app.scheduling.explanations import TEMPLATES, PREDICTION_UNAVAILABLE
from app.scheduling.policy import defaults, validate
from app.scheduling.scoring import RULE_DETERMINISTIC_FINDING
from tests.ml_helpers import build_fixture_dataset
from tests.scheduling_helpers import NOW, make_application, make_backup
from tests.test_scheduling_evaluation import _add_observed_costs


@pytest.fixture()
def dataset(tmp_path):
    directory = build_fixture_dataset(tmp_path / "p7-fixture", rows=160, groups=32)
    _add_observed_costs(directory)
    return load_from_directory(directory, dataset_version="fixture-v1",
                               include_policy_features=True, is_research_data=False)


def _predictions(dataset):
    return {s: Prediction(0.3, 0.2) for s in dataset.split_ids("test")}


# ---------------------------------------------------------------------------
# Calibration boundary
# ---------------------------------------------------------------------------


def _fitted(rows=120, seed=3):
    rng = np.random.default_rng(seed)
    x = rng.normal(size=(rows, 2))
    y = (x[:, 0] + rng.normal(scale=0.8, size=rows) > 0.6).astype(int)
    frame = pd.DataFrame(x, columns=["a", "b"])
    model = LogisticRegression().fit(frame.iloc[:60], y[:60])
    return model, frame.iloc[60:].reset_index(drop=True), list(y[60:])


def test_cross_fitted_calibration_scores_each_group_out_of_fold():
    model, frame, labels = _fitted()
    groups = [f"G{i % 6}" for i in range(len(labels))]
    estimate = cross_fitted_estimate(estimator=model, frame=frame, labels=labels,
                                     groups=groups, method="SIGMOID")
    assert estimate is not None
    assert estimate["groups"] == 6 and estimate["folds"] == 5
    assert estimate["brier_score"] is not None


def test_cross_fitted_calibration_is_absent_with_too_few_groups():
    model, frame, labels = _fitted()
    assert cross_fitted_estimate(estimator=model, frame=frame, labels=labels,
                                 groups=["G0", "G1"] * 30, method="SIGMOID") is None
    assert cross_fitted_estimate(estimator=model, frame=frame, labels=labels,
                                 groups=None, method="SIGMOID") is None


# ---------------------------------------------------------------------------
# Replay parity with the live planner
# ---------------------------------------------------------------------------


def test_online_parity_withholds_manifest_derived_signals(dataset):
    observed = read_observed_costs(dataset.directory)
    online = build_replay(dataset, _predictions(dataset), observed, split="test",
                          maximum_deferral_hours=None, feature_availability=FEATURES_ONLINE_PARITY)
    extended = build_replay(dataset, _predictions(dataset), observed, split="test",
                            maximum_deferral_hours=None, feature_availability=FEATURES_EXTENDED_OFFLINE)
    assert not any(RULE_DETERMINISTIC_FINDING in c.rule_findings for c in online.candidates)
    assert any(RULE_DETERMINISTIC_FINDING in c.rule_findings for c in extended.candidates)
    # The mismatch sub-indicator is only ever added, so the dependency
    # indicator can differ only when extended information is present.
    differs = sum(1 for a, b in zip(online.candidates, extended.candidates)
                  if a.dependency_indicator != b.dependency_indicator)
    assert differs > 0


def test_report_labels_periodic_as_a_proxy_and_lists_replay_differences(dataset):
    report = evaluation.evaluate(dataset, _predictions(dataset),
                                 EvaluationConfig(budget_fractions=(0.3,), random_repeats=1),
                                 allow_fixture=True)
    labels = {row["strategy"]: row["strategy_label"] for row in report["results"]}
    assert labels["PERIODIC"] == "PERIODIC (offline oldest-first proxy)"
    assert any("exploration heuristic" in d for d in report["replay_differences_from_live_scheduling"])
    assert report["configuration"]["feature_availability"] == FEATURES_ONLINE_PARITY


def test_unknown_feature_availability_is_refused():
    with pytest.raises(evaluation.EvaluationError):
        EvaluationConfig(feature_availability="EVERYTHING").validate()


# ---------------------------------------------------------------------------
# Live dispatch accounting in replay
# ---------------------------------------------------------------------------


def test_dispatch_simulation_mirrors_the_live_rule():
    outcomes = {
        "a": ReplayOutcome(1, 500.0, 1.0, "g"),   # runs long
        "b": ReplayOutcome(1, 100.0, 1.0, "g"),
        "c": ReplayOutcome(0, 50.0, 1.0, "g"),
    }
    estimated = {"a": 200.0, "b": 200.0, "c": 50.0}
    result = simulate_dispatch(["a", "b", "c"], estimated, outcomes, budget_seconds=450.0)
    # a starts (200 <= 450) and consumes 500; b and c no longer fit.
    assert result["dispatch_executed_count"] == 1
    assert result["dispatch_skipped_count"] == 2
    assert result["dispatch_failures_found"] == 1
    assert result["dispatch_recall"] == 0.5
    assert result["dispatch_overrun_seconds"] == 50.0 and result["dispatch_overrun"] is True


def test_comparison_reports_planned_and_dispatch_metrics(dataset):
    report = evaluation.evaluate(dataset, _predictions(dataset),
                                 EvaluationConfig(budget_fractions=(0.3,), random_repeats=1),
                                 allow_fixture=True)
    row = report["results"][0]
    assert "recall" in row and "dispatch_recall" in row and "dispatch_overrun_rate" in row


# ---------------------------------------------------------------------------
# Missing predictions and planning time
# ---------------------------------------------------------------------------


def test_unscored_explanation_names_the_exploration_heuristic():
    text = TEMPLATES[PREDICTION_UNAVAILABLE].lower()
    assert "exploration heuristic" in text and "not a model-estimated uncertainty" in text


def test_planning_duration_is_recorded_in_the_snapshot(db_session):
    make_application(db_session)
    make_backup(db_session, "BK-0001", created_at=NOW - timedelta(hours=1))
    plan = planning.generate_plan(db_session, validate(replace(defaults(), verification_budget_seconds=900)))
    selection = json.loads(plan.configuration_snapshot)["selection"]
    assert isinstance(selection["planning_duration_ms"], float)
    assert selection["planning_duration_ms"] >= 0


# ---------------------------------------------------------------------------
# Experiment report compiler
# ---------------------------------------------------------------------------


def test_experiment_report_marks_every_section_pending_without_data(db_session, tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "research_data_dir", str(tmp_path))
    report = experiments.compile_report(db_session, experiments.load_config(), "empty")
    assert {v["status"] for v in report["experiments"].values()} == {"PENDING"}
    directory = experiments.write_report(report, "empty")
    text = (directory / "report.md").read_text(encoding="utf-8")
    assert text.count("**PENDING**") >= 5
    assert not list(directory.glob("*.csv"))
    with pytest.raises(experiments.ExperimentError):
        experiments.write_report(report, "empty")


def test_experiment_report_uses_recorded_durations(db_session, tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "research_data_dir", str(tmp_path))
    make_application(db_session)
    make_backup(db_session, "BK-0001")
    section = experiments.experiment_6(db_session)
    assert section["status"] == "AVAILABLE"
    assert section["backup_duration_seconds"]["NON_RESEARCH"]["count"] == 1


@pytest.mark.parametrize("name", ["../etc", "a/b", "", ".hidden"])
def test_experiment_names_are_pattern_checked(name):
    with pytest.raises(experiments.ExperimentError):
        experiments.load_config(name)
    with pytest.raises(experiments.ExperimentError):
        experiments.write_report({"experiments": {}}, name)


def test_bundled_config_is_a_template_with_no_results():
    config = experiments.load_config()
    assert config["dataset"]["dataset_version"] is None
    assert config["models"]["model_id"] is None
    assert config["scheduling"]["feature_availability"] == FEATURES_ONLINE_PARITY
