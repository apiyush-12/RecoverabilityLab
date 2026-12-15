"""Offline scheduling evaluation harness. TEST-ONLY FIXTURE DATA.

Every number produced here comes from a synthetic fixture with planted
signal. These tests prove the harness computes what it says, keeps labels
away from the strategies, and refuses inputs that would make a result
misleading. They say nothing about how any strategy performs on real
recovery failures.
"""
from __future__ import annotations

import csv
import random
from pathlib import Path

import pytest

from app.config import get_settings
from app.ml.dataset import load_from_directory
from app.models.enums import MODEL_ORIGIN_FIXTURE, MODEL_ORIGIN_RESEARCH
from app.scheduling import evaluation
from app.scheduling.evaluation import (
    BASELINES,
    EvaluationConfig,
    EvaluationError,
    Prediction,
    ReplayOutcome,
    build_replay,
    compare,
    read_observed_costs,
    selection_metrics,
    tune_weights,
)
from tests.ml_helpers import build_fixture_dataset


def _add_observed_costs(directory: Path, seed: int = 5) -> None:
    """Rewrite outcomes.csv with a synthetic observed-duration column."""
    path = directory / "outcomes.csv"
    with path.open(encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    rng = random.Random(seed)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=["sample_id", "label",
                                                    evaluation.OBSERVED_COST_COLUMN])
        writer.writeheader()
        for row in rows:
            writer.writerow({**row, evaluation.OBSERVED_COST_COLUMN:
                             round(rng.uniform(60, 600), 1)})


@pytest.fixture()
def dataset(tmp_path):
    directory = build_fixture_dataset(tmp_path / "sched-fixture", rows=160, groups=32)
    _add_observed_costs(directory)
    return load_from_directory(directory, dataset_version="fixture-v1",
                               include_policy_features=True, is_research_data=False)


def _predictions(dataset, split="test"):
    """Synthetic predictions derived from features only, never from labels."""
    result = {}
    for sample_id in dataset.split_ids(split):
        features = dataset.features[sample_id]
        risk = min(0.95, 0.05 + 0.1 * (features.get("warning_count") or 0)
                   + 0.1 * (features.get("dependency_metadata_mismatch_count") or 0))
        result[sample_id] = Prediction(risk, round(abs(0.5 - risk), 3))
    return result


def _replay(dataset, split="test"):
    return build_replay(dataset, _predictions(dataset, split), read_observed_costs(
        dataset.directory), split=split, maximum_deferral_hours=None)


def test_replay_candidates_never_contain_labels_or_observed_costs(dataset):
    import statistics

    replay = _replay(dataset)
    observed = read_observed_costs(dataset.directory)
    training_median = round(statistics.median(
        observed[s] for s in dataset.split_ids("train")), 1)
    for candidate in replay.candidates:
        assert not hasattr(candidate, "label")
        assert not hasattr(candidate, "observed_cost_seconds")
        # The estimate is the training-split median, never the row's own duration.
        assert candidate.estimated_cost_seconds == training_median
    assert replay.cost_method == "TRAINING_SPLIT_MEDIAN"


def test_selections_do_not_change_when_labels_are_permuted(dataset):
    """If a strategy could see labels, shuffling them would move its choices."""
    replay = _replay(dataset)
    config = EvaluationConfig(budget_fractions=(0.3,), random_repeats=1)
    baseline = compare(replay, config)
    labels = [o.label for o in replay.outcomes.values()]
    random.Random(1).shuffle(labels)
    permuted = {
        key: ReplayOutcome(label, o.observed_cost_seconds, o.criticality, o.group)
        for (key, o), label in zip(replay.outcomes.items(), labels)
    }
    shuffled = evaluation.Replay(replay.candidates, permuted, replay.excluded, replay.cost_method)
    shuffled_result = compare(shuffled, config)
    for before, after in zip(baseline["results"], shuffled_result["results"]):
        assert before["selected_count"] == after["selected_count"]
        assert before["actual_cost_seconds"] == after["actual_cost_seconds"]


def test_every_strategy_sees_the_same_pool_and_budget(dataset):
    result = compare(_replay(dataset), EvaluationConfig(budget_fractions=(0.2, 0.5),
                                                        random_repeats=3))
    names = {row["strategy"] for row in result["results"]}
    assert set(BASELINES) <= names
    random_rows = [r for r in result["results"] if r["strategy"] == "RANDOM"]
    assert all(r["runs"] == 3 for r in random_rows)
    others = [r for r in result["results"] if r["strategy"] != "RANDOM"]
    assert all(r["runs"] == 1 for r in others)


def test_metrics_are_computed_exactly_on_a_hand_example():
    outcomes = {
        "a": ReplayOutcome(1, 100.0, 1.0, "g1"),
        "b": ReplayOutcome(0, 200.0, 0.5, "g1"),
        "c": ReplayOutcome(1, 300.0, 0.25, "g2"),
        "d": ReplayOutcome(0, 50.0, 0.5, "g2"),
    }
    metrics = selection_metrics(["a", "b"], ["a", "b", "c", "d"], outcomes, budget_seconds=250)
    assert metrics["failures_found"] == 1
    assert metrics["failures_missed"] == 1
    assert metrics["healthy_verified"] == 1
    assert metrics["recall"] == 0.5
    assert metrics["precision"] == 0.5
    assert metrics["actual_cost_seconds"] == 300.0
    assert metrics["failures_per_hour"] == pytest.approx(1 / (300 / 3600))
    assert metrics["overrun_seconds"] == 50.0 and metrics["overrun"] is True
    assert metrics["criticality_weighted_recall"] == pytest.approx(1.0 / 1.25)


def test_metrics_are_undefined_rather_than_zero_without_failures():
    outcomes = {"a": ReplayOutcome(0, 100.0, 1.0, "g")}
    metrics = selection_metrics([], ["a"], outcomes, budget_seconds=100)
    assert metrics["recall"] is None and metrics["precision"] is None


def test_fixture_dataset_is_refused_without_explicit_test_permission(dataset):
    with pytest.raises(EvaluationError, match="not research data"):
        evaluation.evaluate(dataset, _predictions(dataset), EvaluationConfig())


def test_fixture_evaluation_is_labelled_not_research_evidence(dataset):
    report = evaluation.evaluate(
        dataset, _predictions(dataset), EvaluationConfig(budget_fractions=(0.2,),
                                                         random_repeats=2),
        model_info={"origin": MODEL_ORIGIN_FIXTURE, "dataset_version": "fixture-v1"},
        allow_fixture=True,
    )
    assert report["results_are_research_evidence"] is False
    assert report["evidence_note"].startswith("NOT research evidence")


def test_non_research_model_is_refused(dataset):
    dataset.is_research_data = True
    with pytest.raises(EvaluationError, match="not research-trained"):
        evaluation.evaluate(dataset, _predictions(dataset), EvaluationConfig(),
                            model_info={"origin": MODEL_ORIGIN_FIXTURE})


def test_model_from_another_dataset_is_refused(dataset):
    dataset.is_research_data = True
    with pytest.raises(EvaluationError, match="held out"):
        evaluation.evaluate(dataset, _predictions(dataset), EvaluationConfig(),
                            model_info={"origin": MODEL_ORIGIN_RESEARCH,
                                        "dataset_version": "other"})


def test_training_split_cannot_be_evaluated():
    with pytest.raises(EvaluationError):
        EvaluationConfig(split="train").validate()


def test_weights_can_only_be_tuned_on_validation(dataset):
    with pytest.raises(EvaluationError, match="validation split only"):
        tune_weights(_replay(dataset), split="test")
    result = tune_weights(_replay(dataset, "validation"), split="validation",
                          budget_fractions=(0.3,),
                          grid={"risk": (1.0,), "uncertainty": (0.0, 1.0),
                                "dependency": (0.0,), "urgency": (0.0,)})
    assert result["candidates_evaluated"] == 2


def test_missing_observed_cost_column_is_refused(tmp_path):
    directory = build_fixture_dataset(tmp_path / "no-costs")
    with pytest.raises(EvaluationError, match="observed"):
        read_observed_costs(directory)


def test_rows_without_observed_cost_are_excluded_and_counted(dataset):
    observed = read_observed_costs(dataset.directory)
    test_ids = dataset.split_ids("test")
    observed[test_ids[0]] = None
    replay = build_replay(dataset, _predictions(dataset), observed, split="test",
                          maximum_deferral_hours=None)
    assert replay.excluded == {test_ids[0]: "NO_OBSERVED_COST"}


def test_grouped_resampling_needs_enough_groups(dataset):
    replay = _replay(dataset)
    config = EvaluationConfig(budget_fractions=(0.3,), resampling="GROUP_BOOTSTRAP",
                              bootstrap_replicates=25, random_repeats=1,
                              min_groups_for_intervals=1000)
    result = compare(replay, config)
    assert result["pool_count"] == 1
    assert "no interval is reported" in result["notes"][0]


def test_grouped_resampling_reports_intervals(dataset):
    replay = _replay(dataset)
    config = EvaluationConfig(budget_fractions=(0.3,), resampling="GROUP_BOOTSTRAP",
                              bootstrap_replicates=25, random_repeats=1,
                              min_groups_for_intervals=3, strategies=("RISK_ONLY",))
    result = compare(replay, config)
    assert result["pool_count"] == 25
    row = result["results"][0]
    assert "interval_95" in row["recall"]


def test_ablations_run_alongside_baselines(dataset):
    config = EvaluationConfig(budget_fractions=(0.3,), random_repeats=1,
                              strategies=evaluation.ABLATIONS)
    names = [row["strategy"] for row in compare(_replay(dataset), config)["results"]]
    assert sorted(names) == sorted(evaluation.ABLATIONS)


def test_reports_are_written_only_under_the_research_directory(dataset, tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "research_data_dir", str(tmp_path / "research"))
    report = evaluation.evaluate(dataset, _predictions(dataset),
                                 EvaluationConfig(budget_fractions=(0.2,), random_repeats=1),
                                 allow_fixture=True)
    directory = evaluation.write_report(report, "fixture-eval-1")
    assert directory.parent == tmp_path / "research" / "scheduling_evaluations"
    assert (directory / "report.json").is_file() and (directory / "results.csv").is_file()
    with pytest.raises(EvaluationError):
        evaluation.write_report(report, "fixture-eval-1")
    for bad in ("../escape", "a/b", ".hidden", ""):
        with pytest.raises(EvaluationError):
            evaluation.evaluation_dir(bad)


def test_score_with_model_uses_the_registered_artifact(dataset, db_session):
    """A fixture-trained model scores held-out rows from features alone."""
    from app.ml.config import TrainingConfig
    from app.ml.registry import save_model
    from app.ml.training import train

    trained = train(dataset, TrainingConfig(dataset_version="fixture-v1", seed=31))
    record = save_model(db_session, trained, model_version="v001")
    assert record.origin == MODEL_ORIGIN_FIXTURE
    ids = dataset.split_ids("test")
    predictions = evaluation.score_with_model(dataset, record, ids)
    assert set(predictions) == set(ids)
    assert all(0.0 <= p.failure_probability <= 1.0 for p in predictions.values())
