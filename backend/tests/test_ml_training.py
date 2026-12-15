"""The training pipeline and model selection.

Two properties matter more than the scores. The held-out test split must
not take part in selection or calibration, and selection must not be
decided by accuracy, which a model that never predicts a failure can
score well on.
"""
from __future__ import annotations

import pytest

from app.ml.config import (
    DEFAULT_SELECTION_METRIC,
    SELECTION_METRICS,
    CalibrationConfig,
    TrainingConfig,
    UncertaintyConfig,
)
from app.ml.dataset import DatasetError
from app.ml.training import (
    SELECTION_POLICY,
    TIE_MARGIN,
    Candidate,
    build_pipeline,
    select_candidate,
    software_versions,
    train,
)
from app.ml.evaluation import evaluate
from app.ml.preprocessing import feature_layout
from app.models.enums import (
    MODEL_TYPE_LOGISTIC_REGRESSION,
    MODEL_TYPE_MAJORITY_BASELINE,
    MODEL_TYPE_RANDOM_FOREST,
)
from app.research.schema import predictor_names
from tests.ml_helpers import build_fixture_dataset, load_fixture


@pytest.fixture(scope="module")
def result(request):
    directory = build_fixture_dataset(
        request.config.invocation_params.dir / ".ml-training-fixture"
    )
    dataset = load_fixture(directory)
    return train(dataset, TrainingConfig(dataset_version="fixture-v1", seed=13))


# ---------------------------------------------------------------------------
# Candidates
# ---------------------------------------------------------------------------


def test_both_model_families_are_trained(result):
    types = {candidate.model_type for candidate in result.candidates}
    assert MODEL_TYPE_LOGISTIC_REGRESSION in types
    assert MODEL_TYPE_RANDOM_FOREST in types


def test_a_majority_baseline_is_included(result):
    """Without a baseline there is nothing to say the model beat."""
    types = {candidate.model_type for candidate in result.candidates}
    assert MODEL_TYPE_MAJORITY_BASELINE in types


def test_the_deterministic_rule_baseline_is_included(result):
    names = {candidate.name for candidate in result.candidates}
    assert "deterministic_rule_baseline" in names


def test_baselines_are_not_selectable(result):
    for candidate in result.candidates:
        if candidate.model_type == MODEL_TYPE_MAJORITY_BASELINE:
            assert candidate.selectable is False


def test_the_selected_model_is_a_learned_one(result):
    assert result.selected_type in {
        MODEL_TYPE_LOGISTIC_REGRESSION,
        MODEL_TYPE_RANDOM_FOREST,
    }


def test_the_selected_model_beats_the_majority_baseline(result):
    baseline = next(
        c for c in result.candidates if c.model_type == MODEL_TYPE_MAJORITY_BASELINE
    )
    selected = next(c for c in result.candidates if c.name == result.selected_name)
    assert selected.validation.score(DEFAULT_SELECTION_METRIC) > baseline.validation.score(
        DEFAULT_SELECTION_METRIC
    )


# ---------------------------------------------------------------------------
# Selection policy
# ---------------------------------------------------------------------------


def test_accuracy_is_not_a_selection_metric():
    """Accuracy rewards a model that never predicts the minority class."""
    assert "accuracy" not in SELECTION_METRICS


def test_the_default_selection_metric_is_average_precision():
    assert DEFAULT_SELECTION_METRIC == "average_precision"


def test_the_selection_policy_is_recorded(result):
    assert SELECTION_POLICY
    assert result.selection_rationale


def test_select_candidate_prefers_the_higher_metric():
    weak = Candidate(
        name="weak",
        model_type=MODEL_TYPE_LOGISTIC_REGRESSION,
        pipeline=object(),
        validation=evaluate(
            partition="validation", labels=[1, 0, 1, 0], probabilities=[0.4, 0.6, 0.3, 0.7]
        ),
    )
    strong = Candidate(
        name="strong",
        model_type=MODEL_TYPE_RANDOM_FOREST,
        pipeline=object(),
        validation=evaluate(
            partition="validation", labels=[1, 0, 1, 0], probabilities=[0.9, 0.1, 0.8, 0.2]
        ),
    )
    chosen, rationale = select_candidate([weak, strong], DEFAULT_SELECTION_METRIC)
    assert chosen.name == "strong"
    assert rationale


def test_select_candidate_ignores_unselectable_candidates():
    baseline = Candidate(
        name="majority_class_baseline",
        model_type=MODEL_TYPE_MAJORITY_BASELINE,
        pipeline=object(),
        validation=evaluate(
            partition="validation", labels=[1, 0, 1, 0], probabilities=[0.9, 0.9, 0.9, 0.9]
        ),
        selectable=False,
    )
    learned = Candidate(
        name="logistic_regression",
        model_type=MODEL_TYPE_LOGISTIC_REGRESSION,
        pipeline=object(),
        validation=evaluate(
            partition="validation", labels=[1, 0, 1, 0], probabilities=[0.6, 0.4, 0.55, 0.45]
        ),
    )
    chosen, _ = select_candidate([baseline, learned], DEFAULT_SELECTION_METRIC)
    assert chosen.name == "logistic_regression"


def test_tie_margin_is_small_and_explicit():
    assert 0 < TIE_MARGIN < 0.1


# ---------------------------------------------------------------------------
# The held-out split
# ---------------------------------------------------------------------------


def test_test_metrics_are_produced_once(result):
    assert result.test_metrics is not None
    assert result.test_metrics.partition == "test"


def test_candidates_are_scored_on_validation_not_test(result):
    for candidate in result.candidates:
        assert candidate.validation.partition == "validation"


def test_calibration_is_fitted_on_validation(result):
    text = " ".join(str(value) for value in result.calibration.as_dict().values()).lower()
    assert "validation" in text


def test_no_test_split_still_trains(tmp_path):
    directory = build_fixture_dataset(tmp_path / "notest", with_test_split=False)
    dataset = load_fixture(directory)
    outcome = train(dataset, TrainingConfig(dataset_version="fixture-v1", seed=2))
    assert outcome.test_metrics is None
    assert any("test" in warning.lower() for warning in outcome.warnings)


def test_holdout_is_scored_when_present(tmp_path):
    directory = build_fixture_dataset(tmp_path / "ho", with_holdout=True)
    dataset = load_fixture(directory)
    outcome = train(dataset, TrainingConfig(dataset_version="fixture-v1", seed=2))
    assert outcome.holdout_metrics is not None


# ---------------------------------------------------------------------------
# Reproducibility and provenance
# ---------------------------------------------------------------------------


def test_training_is_reproducible_for_a_seed(tmp_path):
    directory = build_fixture_dataset(tmp_path / "repro")
    config = TrainingConfig(dataset_version="fixture-v1", seed=99)
    first = train(load_fixture(directory), config)
    second = train(load_fixture(directory), config)
    assert first.selected_name == second.selected_name
    assert first.validation_metrics.score("average_precision") == pytest.approx(
        second.validation_metrics.score("average_precision")
    )


def test_software_versions_are_recorded():
    versions = software_versions()
    assert "scikit_learn" in versions
    assert "python" in versions


def test_result_records_the_software_versions(result):
    assert result.software_versions["scikit_learn"]


def test_report_is_json_friendly(result):
    report = result.report()
    assert report["selected_model"] == result.selected_name
    assert report["is_research_model"] is False
    assert isinstance(report["model_comparison"], list)


def test_comparison_table_marks_the_selection(result):
    rows = result.comparison_table()
    selected = [row for row in rows if row["selected"]]
    assert len(selected) == 1
    assert selected[0]["model"] == result.selected_name


# ---------------------------------------------------------------------------
# Fixture provenance
# ---------------------------------------------------------------------------


def test_fixture_training_warns_loudly(result):
    assert result.is_research_model is False
    assert any("fixture" in warning.lower() for warning in result.warnings)


def test_the_fixture_warning_comes_first(result):
    assert "fixture" in result.warnings[0].lower()


# ---------------------------------------------------------------------------
# Pipelines and configuration
# ---------------------------------------------------------------------------


def test_logistic_regression_pipeline_scales_features():
    layout = feature_layout(predictor_names())
    pipeline = build_pipeline(
        MODEL_TYPE_LOGISTIC_REGRESSION,
        layout,
        TrainingConfig(dataset_version="v1"),
        seed=1,
    )
    assert "preprocess" in pipeline.named_steps
    assert "model" in pipeline.named_steps


def test_random_forest_pipeline_is_built():
    layout = feature_layout(predictor_names())
    pipeline = build_pipeline(
        MODEL_TYPE_RANDOM_FOREST, layout, TrainingConfig(dataset_version="v1"), seed=1
    )
    assert pipeline.named_steps["model"].__class__.__name__ == "RandomForestClassifier"


def test_uncertainty_can_be_disabled(tmp_path):
    directory = build_fixture_dataset(tmp_path / "nounc")
    config = TrainingConfig(
        dataset_version="fixture-v1",
        seed=4,
        uncertainty=UncertaintyConfig(enabled=False),
    )
    outcome = train(load_fixture(directory), config)
    assert outcome.ensemble is None
    assert outcome.uncertainty_notes["reason"]


def test_calibration_can_be_disabled(tmp_path):
    directory = build_fixture_dataset(tmp_path / "nocal")
    config = TrainingConfig(
        dataset_version="fixture-v1",
        seed=4,
        calibration=CalibrationConfig(method="NONE"),
    )
    outcome = train(load_fixture(directory), config)
    assert outcome.calibration.applied is False


def test_an_invalid_dataset_stops_training(tmp_path):
    directory = build_fixture_dataset(tmp_path / "tiny", rows=20, groups=4)
    with pytest.raises(DatasetError):
        train(load_fixture(directory), TrainingConfig(dataset_version="fixture-v1"))
