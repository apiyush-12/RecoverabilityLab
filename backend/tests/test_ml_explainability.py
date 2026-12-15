"""Explainable risk analysis.

Importance says what the fitted model leans on. It does not say what
causes a restore to fail, and the wording these tests check is there to
stop the two being read as the same claim.
"""
from __future__ import annotations

import pandas as pd
import pytest

from app.ml.config import TrainingConfig
from app.ml.explainability import (
    MAX_INDICATORS,
    build_explanations,
    describe_feature,
    global_importance,
    permutation_report,
    risk_indicators,
)
from app.ml.preprocessing import (
    MISSING_CATEGORY,
    build_frame,
    describe_training_data,
    feature_layout,
)
from app.ml.training import build_pipeline, train
from app.models.enums import MODEL_TYPE_LOGISTIC_REGRESSION, MODEL_TYPE_RANDOM_FOREST
from app.research.schema import predictor_names


@pytest.fixture(scope="module")
def trained(request):
    """One fixture-trained model, reused across the read-only tests here."""
    from tests.ml_helpers import build_fixture_dataset, load_fixture

    directory = build_fixture_dataset(
        request.config.invocation_params.dir / ".ml-explain-fixture"
    )
    dataset = load_fixture(directory)
    return train(dataset, TrainingConfig(dataset_version="fixture-v1", seed=5))


def _frame(dataset, split: str) -> pd.DataFrame:
    rows = [dataset.features[s] for s in dataset.split_ids(split)]
    return build_frame(rows, predictor_names())


# ---------------------------------------------------------------------------
# Global importance
# ---------------------------------------------------------------------------


def test_logistic_regression_importance_is_produced(trained):
    entries = global_importance(
        trained.pipeline, trained.selected_type, trained.feature_columns
    )
    assert entries
    assert all(entry.value >= 0 for entry in entries)


def test_importance_is_sorted_most_important_first(trained):
    entries = global_importance(
        trained.pipeline, trained.selected_type, trained.feature_columns
    )
    values = [entry.value for entry in entries]
    assert values == sorted(values, reverse=True)


def test_one_hot_columns_fold_back_to_their_source_feature(trained):
    """Importance is reported per feature, not per encoded level."""
    entries = global_importance(
        trained.pipeline, trained.selected_type, trained.feature_columns
    )
    names = {entry.feature for entry in entries}
    assert "backup_method" in names
    assert not any("backup_method_" in name for name in names)


def test_random_forest_importance_uses_impurity_decrease(trained):
    layout = feature_layout(trained.feature_columns)
    pipeline = build_pipeline(
        MODEL_TYPE_RANDOM_FOREST,
        layout,
        TrainingConfig(dataset_version="fixture-v1"),
        seed=3,
    )
    train_ids = trained.dataset.split_ids("train")
    frame = build_frame(
        [trained.dataset.features[s] for s in train_ids], trained.feature_columns
    )
    labels = [trained.dataset.labels[s] for s in train_ids]
    pipeline.fit(frame, labels)
    entries = global_importance(
        pipeline, MODEL_TYPE_RANDOM_FOREST, trained.feature_columns
    )
    assert entries
    assert sum(entry.value for entry in entries) > 0


def test_unknown_model_family_returns_nothing_rather_than_inventing(trained):
    entries = global_importance(trained.pipeline, "SOMETHING_ELSE", trained.feature_columns)
    assert entries == []


# ---------------------------------------------------------------------------
# Permutation importance
# ---------------------------------------------------------------------------


def test_permutation_importance_runs_on_validation_data(trained):
    frame = _frame(trained.dataset, "validation")
    labels = [trained.dataset.labels[s] for s in trained.dataset.split_ids("validation")]
    entries, note = permutation_report(trained.calibrated, frame, labels, seed=1, repeats=3)
    assert entries
    assert note


def test_permutation_importance_returns_a_note_on_single_class_data(trained):
    frame = _frame(trained.dataset, "validation")
    entries, note = permutation_report(
        trained.calibrated, frame, [0] * len(frame), seed=1, repeats=2
    )
    assert entries == []
    assert note


# ---------------------------------------------------------------------------
# The bundle
# ---------------------------------------------------------------------------


def test_bundle_states_importance_is_not_causation(trained):
    bundle = build_explanations(
        trained.pipeline, trained.selected_type, trained.feature_columns
    )
    assert "not evidence" in bundle.as_dict()["interpretation"].lower()
    assert "cause" in bundle.as_dict()["interpretation"].lower()


def test_bundle_is_json_friendly(trained):
    payload = build_explanations(
        trained.pipeline, trained.selected_type, trained.feature_columns
    ).as_dict()
    assert isinstance(payload["global_importance"], list)
    assert isinstance(payload["method_notes"], list)


# ---------------------------------------------------------------------------
# Per-prediction indicators
# ---------------------------------------------------------------------------


def test_indicators_describe_observed_metadata():
    features = {"warning_count": 3, "file_count": 12}
    indicators = risk_indicators(features, None, top_features=["warning_count"])
    assert indicators
    assert indicators[0].feature == "warning_count"


def test_indicators_are_capped():
    features = {name: 1 for name in predictor_names()}
    indicators = risk_indicators(features, None, top_features=predictor_names())
    assert len(indicators) <= MAX_INDICATORS


def test_missing_history_is_flagged_as_an_indicator():
    features = {
        "previous_backup_count": None,
        "previous_verification_count": None,
        "previous_verification_failure_rate": None,
    }
    indicators = risk_indicators(features, None)
    assert any(indicator.kind == "missing_history" for indicator in indicators)


def test_value_outside_the_training_range_is_flagged():
    columns = ["file_count"]
    frame = build_frame([{"file_count": value} for value in (10, 20, 30)], columns)
    distribution = describe_training_data(frame, feature_layout(columns))
    indicators = risk_indicators({"file_count": 9_000_000}, distribution)
    assert any(indicator.kind == "outside_training_range" for indicator in indicators)


def test_unseen_category_is_flagged():
    columns = ["backup_method"]
    frame = build_frame([{"backup_method": "PG_DUMP"}] * 3, columns)
    distribution = describe_training_data(frame, feature_layout(columns))
    indicators = risk_indicators({"backup_method": "BRAND_NEW"}, distribution)
    assert any(indicator.kind == "unseen_category" for indicator in indicators)


def test_a_familiar_value_is_not_flagged_as_unfamiliar():
    columns = ["backup_method"]
    frame = build_frame([{"backup_method": "PG_DUMP"}] * 3, columns)
    distribution = describe_training_data(frame, feature_layout(columns))
    indicators = risk_indicators({"backup_method": "PG_DUMP"}, distribution)
    assert not any(indicator.kind == "unseen_category" for indicator in indicators)


def test_missing_category_marker_is_not_treated_as_unseen():
    columns = ["backup_method"]
    frame = build_frame(
        [{"backup_method": "PG_DUMP"}, {"backup_method": None}], columns
    )
    distribution = describe_training_data(frame, feature_layout(columns))
    assert MISSING_CATEGORY in distribution.categories["backup_method"]


def test_indicators_are_serialisable():
    indicators = risk_indicators({"warning_count": 2}, None, top_features=["warning_count"])
    payload = [indicator.as_dict() for indicator in indicators]
    assert all({"feature", "value", "description", "kind"} == set(item) for item in payload)


def test_describe_feature_uses_the_schema_description():
    assert describe_feature("warning_count") != "warning_count"


def test_describe_feature_falls_back_to_the_name():
    assert describe_feature("not_a_real_feature") == "not_a_real_feature"


def test_logistic_regression_type_constant_is_used(trained):
    assert trained.selected_type in {
        MODEL_TYPE_LOGISTIC_REGRESSION,
        MODEL_TYPE_RANDOM_FOREST,
    }
