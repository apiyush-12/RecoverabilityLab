"""Feature preparation.

The behaviour that matters here is the treatment of absent values. A
missing measurement must stay missing through to the imputer, with an
indicator column recording that it was missing, rather than quietly
becoming a zero that the model reads as a real observation.
"""
from __future__ import annotations

import numpy as np
import pytest

from app.ml.preprocessing import (
    MISSING_CATEGORY,
    build_frame,
    build_preprocessor,
    default_feature_columns,
    describe_training_data,
    feature_layout,
)
from app.research.schema import policy_names, predictor_names


def test_default_columns_are_predictors_only():
    assert default_feature_columns() == predictor_names()


def test_policy_features_are_opt_in():
    columns = default_feature_columns(include_policy=True)
    assert set(policy_names()) <= set(columns)


def test_layout_splits_numeric_from_categorical():
    layout = feature_layout(predictor_names())
    assert "backup_size_bytes" in layout.numeric
    assert "backup_method" in layout.categorical
    assert not set(layout.numeric) & set(layout.categorical)


def test_booleans_are_treated_as_categories():
    """A boolean has no meaningful scale, so it is one-hot encoded."""
    layout = feature_layout(predictor_names())
    assert "schema_version_changed" in layout.categorical


def test_build_frame_keeps_column_order():
    columns = ["file_count", "warning_count", "backup_method"]
    frame = build_frame([{"warning_count": 1, "file_count": 2, "backup_method": "A"}], columns)
    assert list(frame.columns) == columns


def test_build_frame_creates_absent_columns_as_null():
    frame = build_frame([{"file_count": 3}], ["file_count", "warning_count"])
    assert frame["warning_count"].isna().all()


def test_build_frame_drops_unexpected_columns():
    """An extra field must not shift the feature order."""
    frame = build_frame(
        [{"file_count": 3, "restore_failed": 1}], ["file_count", "warning_count"]
    )
    assert "restore_failed" not in frame.columns


@pytest.mark.parametrize("absent", [None, "", "   "])
def test_absent_category_becomes_the_missing_marker(absent):
    frame = build_frame([{"backup_method": absent}], ["backup_method"])
    assert frame.loc[0, "backup_method"] == MISSING_CATEGORY


def test_missing_numeric_is_not_turned_into_zero():
    frame = build_frame([{"file_count": None}], ["file_count"])
    assert frame["file_count"].isna().all()


def test_preprocessor_adds_a_missing_indicator():
    columns = ["file_count", "warning_count", "backup_method"]
    layout = feature_layout(columns)
    rows = [
        {"file_count": 10, "warning_count": 0, "backup_method": "PG_DUMP"},
        {"file_count": None, "warning_count": 2, "backup_method": "PG_DUMP"},
        {"file_count": 30, "warning_count": 1, "backup_method": "PG_DUMP_CUSTOM"},
    ]
    frame = build_frame(rows, columns)
    transformed = build_preprocessor(layout, scale=False).fit_transform(frame)
    names = list(build_preprocessor(layout, scale=False).fit(frame).get_feature_names_out())
    assert any("missingindicator" in name for name in names)
    assert np.isfinite(transformed).all()


def test_unseen_category_does_not_crash_the_encoder():
    """handle_unknown='ignore': an unfamiliar value encodes as all zeros."""
    columns = ["backup_method"]
    layout = feature_layout(columns)
    preprocessor = build_preprocessor(layout, scale=False)
    preprocessor.fit(build_frame([{"backup_method": "PG_DUMP"}] * 3, columns))
    out = preprocessor.transform(build_frame([{"backup_method": "SOMETHING_NEW"}], columns))
    assert out.shape[0] == 1
    assert out.sum() == 0


def test_scaling_is_optional():
    columns = ["file_count"]
    layout = feature_layout(columns)
    rows = [{"file_count": value} for value in (1, 100, 10_000)]
    frame = build_frame(rows, columns)
    unscaled = build_preprocessor(layout, scale=False).fit_transform(frame)
    scaled = build_preprocessor(layout, scale=True).fit_transform(frame)
    assert unscaled.max() > 1000
    assert abs(scaled.mean()) < 1e-9


def test_describe_training_data_records_ranges_and_categories():
    columns = ["file_count", "backup_method"]
    rows = [
        {"file_count": 5, "backup_method": "PG_DUMP"},
        {"file_count": 50, "backup_method": "PG_DUMP_CUSTOM"},
        {"file_count": None, "backup_method": None},
    ]
    frame = build_frame(rows, columns)
    distribution = describe_training_data(frame, feature_layout(columns))
    assert distribution.numeric_ranges["file_count"]["min"] == 5
    assert distribution.numeric_ranges["file_count"]["max"] == 50
    assert set(distribution.categories["backup_method"]) >= {
        "PG_DUMP",
        "PG_DUMP_CUSTOM",
        MISSING_CATEGORY,
    }
    assert distribution.row_count == 3


def test_describe_training_data_records_missing_rates():
    columns = ["file_count"]
    frame = build_frame([{"file_count": 1}, {"file_count": None}], columns)
    distribution = describe_training_data(frame, feature_layout(columns))
    assert distribution.missing_rates["file_count"] == pytest.approx(0.5)


def test_preprocessor_is_fitted_on_training_rows_only(fixture_dataset):
    """Fitting on evaluation rows would leak their distribution into training."""
    columns = predictor_names()
    layout = feature_layout(columns)
    train_rows = [fixture_dataset.features[s] for s in fixture_dataset.split_ids("train")]
    test_rows = [fixture_dataset.features[s] for s in fixture_dataset.split_ids("test")]
    preprocessor = build_preprocessor(layout, scale=True)
    preprocessor.fit(build_frame(train_rows, columns))
    before = preprocessor.named_transformers_["numeric"].named_steps["scale"].mean_.copy()
    preprocessor.transform(build_frame(test_rows, columns))
    after = preprocessor.named_transformers_["numeric"].named_steps["scale"].mean_
    assert np.allclose(before, after)
