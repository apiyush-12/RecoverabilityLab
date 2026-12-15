"""Leakage prevention tests.

The feature matrix must never carry the outcome, nor an identifier a model
could memorise, nor a group shared across splits.
"""
from __future__ import annotations

import pytest

from app.models.enums import SPLIT_TEST, SPLIT_TRAIN, SPLIT_VALIDATION
from app.research import leakage, schema


def test_the_declared_predictor_list_is_itself_clean():
    report = leakage.check_columns(schema.feature_matrix_columns())

    assert report.forbidden_columns == []
    assert report.identifier_columns == []
    assert report.fatal is False


@pytest.mark.parametrize(
    "column",
    [
        "scenario_type",
        "injected_fault_type",
        "fault_severity",
        "expected_outcome",
        "actual_outcome",
        "restore_failed",
        "verification_status",
        "failure_category",
        "label",
    ],
)
def test_outcome_columns_are_rejected(column):
    report = leakage.check_columns([*schema.predictor_names(), column])

    assert column in report.forbidden_columns
    assert report.fatal is True


@pytest.mark.parametrize("column", ["backup_id", "scenario_id", "verification_id"])
def test_identifiers_are_rejected_as_features(column):
    report = leakage.check_columns([*schema.predictor_names(), column])

    # An id is caught either by the "_id" substring rule or by the explicit
    # identifier list; both are structural failures.
    assert column in report.forbidden_columns + report.identifier_columns
    assert report.fatal is True


def test_sample_id_is_allowed_as_a_trace_column():
    report = leakage.check_columns(["sample_id", *schema.predictor_names()])

    assert report.forbidden_columns == []
    assert report.identifier_columns == []


def test_an_unexpected_column_is_warned_about_but_not_fatal():
    report = leakage.check_columns([*schema.feature_matrix_columns(), "some_extra_column"])

    assert report.fatal is False
    assert any("some_extra_column" in warning for warning in report.warnings)


def test_a_perfect_separator_is_reported():
    # "noise" takes three values, each spanning both labels, so only "tell"
    # separates the classes.
    rows = [{"tell": index % 2, "noise": index % 3} for index in range(12)]
    labels = [index % 2 for index in range(12)]

    separators = leakage.find_perfect_separators(rows, labels, ["tell", "noise"])

    assert [entry["column"] for entry in separators] == ["tell"]


def test_separator_detection_needs_both_classes_and_enough_rows():
    rows = [{"tell": index} for index in range(10)]

    assert leakage.find_perfect_separators(rows, [0] * 10, ["tell"]) == []
    assert leakage.find_perfect_separators(rows[:4], [0, 1, 0, 1], ["tell"]) == []


def test_a_perfect_separator_is_a_warning_not_a_structural_failure():
    rows = [{"tell": index % 2} for index in range(10)]
    labels = [index % 2 for index in range(10)]

    report = leakage.audit(columns=["tell"], rows=rows, labels=labels)

    assert report.perfectly_separating_columns
    assert report.fatal is False
    assert any("perfectly" in warning for warning in report.warnings)


def test_group_overlap_between_splits_is_detected():
    overlap = leakage.check_split_groups(
        {
            SPLIT_TRAIN: ["G-001", "G-002"],
            SPLIT_VALIDATION: ["G-002"],
            SPLIT_TEST: ["G-003"],
        }
    )

    assert overlap == [{"group": "G-002", "splits": [SPLIT_TRAIN, SPLIT_VALIDATION]}]


def test_disjoint_splits_report_no_overlap():
    overlap = leakage.check_split_groups(
        {SPLIT_TRAIN: ["G-001"], SPLIT_VALIDATION: ["G-002"], SPLIT_TEST: ["G-003"]}
    )

    assert overlap == []


def test_assert_no_leakage_raises_on_a_forbidden_column():
    with pytest.raises(leakage.LeakageError) as excinfo:
        leakage.assert_no_leakage(columns=[*schema.predictor_names(), "restore_failed"])

    assert "restore_failed" in str(excinfo.value)


def test_assert_no_leakage_raises_on_group_overlap():
    with pytest.raises(leakage.LeakageError):
        leakage.assert_no_leakage(
            columns=schema.feature_matrix_columns(),
            splits={SPLIT_TRAIN: ["G-001"], SPLIT_TEST: ["G-001"]},
        )


def test_assert_no_leakage_returns_the_report_when_clean():
    report = leakage.assert_no_leakage(
        columns=schema.feature_matrix_columns(),
        splits={SPLIT_TRAIN: ["G-001"], SPLIT_TEST: ["G-002"]},
    )

    assert report.fatal is False
    assert report.as_dict()["passed"] is True


def test_predictor_and_outcome_column_sets_do_not_intersect():
    predictors = set(schema.feature_matrix_columns())
    outcomes = set(schema.OUTCOME_COLUMNS)
    provenance = set(schema.PROVENANCE_COLUMNS)

    # "sample_id" is the join key shared by every file; nothing else overlaps.
    assert predictors & outcomes <= {"sample_id"}
    assert predictors & provenance <= {"sample_id"}
    assert schema.TARGET_COLUMN in outcomes
    assert schema.TARGET_COLUMN not in predictors
