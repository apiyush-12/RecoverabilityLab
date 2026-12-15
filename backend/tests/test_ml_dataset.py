"""Dataset loading and training-eligibility validation.

Every dataset used here is a test fixture. The point of most of these
tests is the refusal: a dataset that is missing, too small, single-class
or split badly must stop a training run rather than be worked around.
"""
from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest

from app.ml.dataset import (
    DatasetError,
    REQUIRED_FILES,
    assert_feature_columns_clean,
    load_from_directory,
    validate_for_training,
)
from app.research.leakage import ALLOWED_TRACE_COLUMNS
from app.research.schema import (
    FEATURE_SCHEMA_VERSION,
    FORBIDDEN_FEATURE_COLUMNS,
    TARGET_COLUMN,
    policy_names,
    predictor_names,
)
from tests.ml_helpers import build_fixture_dataset, load_fixture


def _rewrite_csv(path: Path, rows: list[dict], fieldnames: list[str]) -> None:
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def _read_csv(path: Path) -> list[dict]:
    with path.open(newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


# ---------------------------------------------------------------------------
# Loading
# ---------------------------------------------------------------------------


def test_fixture_dataset_loads(fixture_dataset):
    assert fixture_dataset.row_count == 160
    assert fixture_dataset.group_count == 32
    assert fixture_dataset.feature_schema_version == FEATURE_SCHEMA_VERSION


def test_fixture_dataset_is_not_research_data(fixture_dataset):
    """The flag that ultimately blocks activation."""
    assert fixture_dataset.is_research_data is False


def test_every_sample_has_a_label(fixture_dataset):
    assert set(fixture_dataset.features) == set(fixture_dataset.labels)
    assert set(fixture_dataset.labels.values()) <= {0, 1}


def test_every_sample_has_a_group(fixture_dataset):
    assert set(fixture_dataset.features) == set(fixture_dataset.groups)


def test_predictor_columns_only(fixture_dataset):
    """No outcome, identifier or future-looking column reaches the matrix."""
    row = next(iter(fixture_dataset.features.values()))
    assert set(row) == set(predictor_names())


def test_policy_features_are_opt_in(fixture_dataset_dir):
    without = load_fixture(fixture_dataset_dir)
    with_policy = load_fixture(fixture_dataset_dir, include_policy_features=True)
    assert not set(policy_names()) & set(
        next(iter(without.features.values()))
    )
    assert set(policy_names()) <= set(next(iter(with_policy.features.values())))


def test_missing_directory_is_refused(tmp_path):
    with pytest.raises(DatasetError, match="no dataset directory"):
        load_from_directory(tmp_path / "absent")


@pytest.mark.parametrize("filename", REQUIRED_FILES)
def test_each_required_file_is_required(fixture_dataset_dir, filename):
    (fixture_dataset_dir / filename).unlink()
    with pytest.raises(DatasetError, match="incomplete"):
        load_from_directory(fixture_dataset_dir)


def test_empty_features_file_is_refused(fixture_dataset_dir):
    columns = ["sample_id", *predictor_names(), *policy_names()]
    _rewrite_csv(fixture_dataset_dir / "features.csv", [], columns)
    with pytest.raises(DatasetError, match="no feature rows"):
        load_from_directory(fixture_dataset_dir)


def test_missing_predictor_column_is_refused(fixture_dataset_dir):
    rows = _read_csv(fixture_dataset_dir / "features.csv")
    columns = [c for c in rows[0] if c != "warning_count"]
    for row in rows:
        row.pop("warning_count", None)
    _rewrite_csv(fixture_dataset_dir / "features.csv", rows, columns)
    with pytest.raises(DatasetError, match="warning_count"):
        load_from_directory(fixture_dataset_dir)


def test_duplicate_sample_id_is_refused(fixture_dataset_dir):
    rows = _read_csv(fixture_dataset_dir / "features.csv")
    rows.append(dict(rows[0]))
    _rewrite_csv(fixture_dataset_dir / "features.csv", rows, list(rows[0]))
    with pytest.raises(DatasetError, match="duplicate sample_id"):
        load_from_directory(fixture_dataset_dir)


def test_unlabelled_row_is_refused(fixture_dataset_dir):
    rows = _read_csv(fixture_dataset_dir / "outcomes.csv")
    _rewrite_csv(
        fixture_dataset_dir / "outcomes.csv", rows[:-5], ["sample_id", TARGET_COLUMN]
    )
    with pytest.raises(DatasetError, match="no outcome row"):
        load_from_directory(fixture_dataset_dir)


def test_non_binary_label_is_refused(fixture_dataset_dir):
    rows = _read_csv(fixture_dataset_dir / "outcomes.csv")
    rows[0][TARGET_COLUMN] = "2"
    _rewrite_csv(
        fixture_dataset_dir / "outcomes.csv", rows, ["sample_id", TARGET_COLUMN]
    )
    with pytest.raises(DatasetError, match="binary task"):
        load_from_directory(fixture_dataset_dir)


def test_non_numeric_label_is_refused(fixture_dataset_dir):
    rows = _read_csv(fixture_dataset_dir / "outcomes.csv")
    rows[0][TARGET_COLUMN] = "maybe"
    _rewrite_csv(
        fixture_dataset_dir / "outcomes.csv", rows, ["sample_id", TARGET_COLUMN]
    )
    with pytest.raises(DatasetError, match="non-numeric"):
        load_from_directory(fixture_dataset_dir)


def test_blank_cell_becomes_none_not_zero(fixture_dataset_dir):
    """A missing measurement must not be read as a measured zero."""
    rows = _read_csv(fixture_dataset_dir / "features.csv")
    rows[0]["warning_count"] = ""
    _rewrite_csv(fixture_dataset_dir / "features.csv", rows, list(rows[0]))
    dataset = load_from_directory(fixture_dataset_dir)
    assert dataset.features[rows[0]["sample_id"]]["warning_count"] is None


# ---------------------------------------------------------------------------
# Leakage
# ---------------------------------------------------------------------------


def test_feature_columns_clean_accepts_the_fixture(fixture_dataset):
    assert_feature_columns_clean(list(next(iter(fixture_dataset.features.values()))))


@pytest.mark.parametrize(
    "forbidden",
    [
        "restore_failed",
        "verification_status",
        "actual_outcome",
        "failure_category",
        "scenario_type",
        "injected_fault_type",
        "split",
        "backup_id",
    ],
)
def test_forbidden_column_is_rejected(forbidden):
    columns = [*predictor_names(), forbidden]
    with pytest.raises(DatasetError):
        assert_feature_columns_clean(columns)


def test_sample_id_is_allowed_as_a_trace_column():
    """The one identifier that may travel with a row, and never as a feature."""
    assert "sample_id" in ALLOWED_TRACE_COLUMNS
    assert "sample_id" in FORBIDDEN_FEATURE_COLUMNS
    assert_feature_columns_clean(["sample_id", *predictor_names()])


# ---------------------------------------------------------------------------
# Training eligibility
# ---------------------------------------------------------------------------


def test_fixture_dataset_is_trainable(fixture_dataset):
    validate_for_training(fixture_dataset)


def test_schema_mismatch_is_refused(tmp_path):
    directory = build_fixture_dataset(tmp_path / "ds", schema_version="0.9")
    dataset = load_fixture(directory)
    with pytest.raises(DatasetError, match="feature schema"):
        validate_for_training(dataset)


def test_too_few_rows_is_refused(tmp_path):
    directory = build_fixture_dataset(tmp_path / "small", rows=20, groups=8)
    dataset = load_fixture(directory)
    with pytest.raises(DatasetError):
        validate_for_training(dataset)


def test_too_few_groups_is_refused(tmp_path):
    directory = build_fixture_dataset(tmp_path / "fewgroups", rows=120, groups=3)
    dataset = load_fixture(directory)
    with pytest.raises(DatasetError):
        validate_for_training(dataset)


def test_missing_training_split_is_refused(fixture_dataset_dir):
    (fixture_dataset_dir / "train.csv").unlink()
    dataset = load_fixture(fixture_dataset_dir)
    with pytest.raises(DatasetError, match="train"):
        validate_for_training(dataset)


def test_missing_validation_split_is_refused(fixture_dataset_dir):
    (fixture_dataset_dir / "validation.csv").unlink()
    dataset = load_fixture(fixture_dataset_dir)
    with pytest.raises(DatasetError, match="validation"):
        validate_for_training(dataset)


def test_group_overlap_between_splits_is_refused(fixture_dataset_dir):
    """Two splits sharing a workload group is leakage, not a warning."""
    train_rows = _read_csv(fixture_dataset_dir / "train.csv")
    validation_rows = _read_csv(fixture_dataset_dir / "validation.csv")
    validation_rows.append(dict(train_rows[0]))
    _rewrite_csv(
        fixture_dataset_dir / "validation.csv", validation_rows, list(train_rows[0])
    )
    dataset = load_fixture(fixture_dataset_dir)
    with pytest.raises(DatasetError):
        validate_for_training(dataset)


def test_unknown_sample_id_in_a_split_is_refused(fixture_dataset_dir):
    rows = _read_csv(fixture_dataset_dir / "train.csv")
    ghost = dict(rows[0])
    ghost["sample_id"] = "S-9999"
    rows.append(ghost)
    _rewrite_csv(fixture_dataset_dir / "train.csv", rows, list(rows[0]))
    dataset = load_fixture(fixture_dataset_dir)
    with pytest.raises(DatasetError, match="S-9999"):
        validate_for_training(dataset)


def test_single_class_training_split_is_refused(fixture_dataset_dir):
    rows = _read_csv(fixture_dataset_dir / "outcomes.csv")
    for row in rows:
        row[TARGET_COLUMN] = "0"
    _rewrite_csv(
        fixture_dataset_dir / "outcomes.csv", rows, ["sample_id", TARGET_COLUMN]
    )
    dataset = load_fixture(fixture_dataset_dir)
    with pytest.raises(DatasetError):
        validate_for_training(dataset)


def test_missing_test_split_warns_but_does_not_refuse(fixture_dataset_dir):
    (fixture_dataset_dir / "test.csv").unlink()
    dataset = load_fixture(fixture_dataset_dir)
    warnings = validate_for_training(dataset)
    assert any("test" in warning.lower() for warning in warnings)


def test_missing_deterministic_rules_warns(fixture_dataset_dir):
    (fixture_dataset_dir / "deterministic_rules.csv").unlink()
    dataset = load_fixture(fixture_dataset_dir)
    warnings = validate_for_training(dataset)
    assert dataset.rules == {}
    assert any("deterministic" in warning.lower() for warning in warnings)


def test_summary_reports_provenance(fixture_dataset):
    summary = fixture_dataset.summary()
    assert summary["is_research_data"] is False
    assert summary["rows"] == 160
    assert set(summary["splits"]) == {"train", "validation", "test"}


def test_holdout_split_is_loaded_when_present(tmp_path):
    directory = build_fixture_dataset(tmp_path / "ho", with_holdout=True)
    dataset = load_fixture(directory)
    assert dataset.split_ids("holdout")
    validate_for_training(dataset)


def test_schema_json_records_the_fixture_marker(fixture_dataset_dir):
    document = json.loads((fixture_dataset_dir / "schema.json").read_text("utf-8"))
    assert document["fixture"] is True
