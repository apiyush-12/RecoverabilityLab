"""Dataset quality analysis tests.

The analyser reports honestly on small, skewed or leaking datasets rather
than smoothing the numbers.
"""
from __future__ import annotations

from typing import Any

import pytest

from app.research import quality

GENERATED_AT = "2026-01-01T00:00:00+00:00"


def feature_row(sample_id: str, size: int, *, warnings: int = 0) -> dict[str, Any]:
    return {
        "sample_id": sample_id,
        "backup_size_bytes": size,
        "file_count": 10,
        "warning_count": warnings,
    }


def outcome_row(sample_id: str, label: int, category: str | None = None) -> dict[str, Any]:
    return {
        "sample_id": sample_id,
        "label": label,
        "failure_category": category,
        "verification_status": "FAILED" if label else "PASSED",
        "total_verification_duration_seconds": 120.0,
    }


def provenance_row(sample_id: str, group: str, **extra: Any) -> dict[str, Any]:
    row = {
        "sample_id": sample_id,
        "workload_group_id": group,
        "scenario_type": "HEALTHY",
        "workload_profile": "SMALL",
        "expected_outcome": "PASSED",
        "actual_outcome": "PASSED",
        "outcome_matched_expectation": True,
    }
    row.update(extra)
    return row


def build_dataset(count: int = 60, positive_every: int = 2):
    features, outcomes, provenance = [], [], []
    for index in range(count):
        sample_id = f"RS-{index:04d}"
        label = 1 if index % positive_every == 0 else 0
        features.append(feature_row(sample_id, 1000 + index * 37))
        outcomes.append(
            outcome_row(sample_id, label, "CHECKSUM_MISMATCH" if label else None)
        )
        provenance.append(provenance_row(sample_id, f"G-{index % 12:03d}"))
    return features, outcomes, provenance


def analyse(features, outcomes, provenance, excluded=(), **kwargs):
    return quality.analyse(
        feature_rows=features,
        outcome_rows=outcomes,
        provenance_rows=provenance,
        excluded_rows=list(excluded),
        generated_at=GENERATED_AT,
        **kwargs,
    )


def test_a_balanced_dataset_reports_its_totals():
    report = analyse(*build_dataset())

    assert report.totals["included_samples"] == 60
    assert report.class_distribution["healthy_label_0"] == 30
    assert report.class_distribution["failed_label_1"] == 30
    assert report.totals["independent_workload_groups"] == 12


def test_a_single_class_dataset_is_unusable():
    features, outcomes, provenance = build_dataset(count=20, positive_every=1)

    report = analyse(features, outcomes, provenance)

    assert report.class_distribution["healthy_label_0"] == 0
    assert report.status == "UNUSABLE"


def test_a_leaking_dataset_is_unusable():
    report = analyse(*build_dataset(), leakage={"passed": False, "forbidden_columns": ["label"]})

    assert report.status == "UNUSABLE"


def test_a_tiny_dataset_is_warned_about_not_hidden():
    features, outcomes, provenance = build_dataset(count=8)

    report = analyse(features, outcomes, provenance)

    assert report.status in ("WARNING", "UNUSABLE")
    assert report.warnings


def test_a_skewed_class_balance_produces_a_warning():
    features, outcomes, provenance = build_dataset(count=60, positive_every=30)

    report = analyse(features, outcomes, provenance)

    assert report.class_distribution["failed_label_1"] == 2
    assert any("balance" in warning.lower() or "class" in warning.lower()
               for warning in report.warnings)


def test_exclusions_are_counted_by_reason():
    features, outcomes, provenance = build_dataset()
    excluded = [
        {"sample_id": "RS-9000", "exclusion_reason": "INFRASTRUCTURE_ERROR"},
        {"sample_id": "RS-9001", "exclusion_reason": "INFRASTRUCTURE_ERROR"},
        {"sample_id": "RS-9002", "exclusion_reason": "SCENARIO_NOT_COMPLETED"},
    ]

    report = analyse(features, outcomes, provenance, excluded=excluded)

    assert report.exclusions["INFRASTRUCTURE_ERROR"] == 2
    assert report.exclusions["SCENARIO_NOT_COMPLETED"] == 1
    assert report.totals["excluded_samples"] == 3


def test_missing_values_are_reported_per_column():
    features, outcomes, provenance = build_dataset(count=20)
    for row in features[:10]:
        row["backup_size_bytes"] = None

    report = analyse(features, outcomes, provenance)

    assert report.missing_values["backup_size_bytes"]["missing"] == 10


def test_duplicate_sample_ids_are_reported():
    features, outcomes, provenance = build_dataset(count=10)
    features.append(dict(features[0]))

    report = analyse(features, outcomes, provenance)

    assert report.duplicates


def test_expected_versus_actual_mismatches_are_surfaced():
    features, outcomes, provenance = build_dataset(count=20)
    provenance[3]["actual_outcome"] = "FAILED"
    provenance[3]["outcome_matched_expectation"] = False

    report = analyse(features, outcomes, provenance)

    assert len(report.expectation_mismatches) == 1
    assert report.expectation_mismatches[0]["sample_id"] == provenance[3]["sample_id"]


def test_point_biserial_detects_a_perfectly_correlated_feature():
    values = [0.0, 0.0, 0.0, 1.0, 1.0, 1.0]
    labels = [0, 0, 0, 1, 1, 1]

    assert quality.point_biserial(values, labels) == pytest.approx(1.0)


def test_point_biserial_is_none_without_variation():
    assert quality.point_biserial([1.0, 1.0, 1.0], [0, 1, 0]) is None
    assert quality.point_biserial([1.0, 2.0, 3.0], [1, 1, 1]) is None


def test_a_strongly_correlated_feature_is_warned_about():
    features, outcomes, provenance = build_dataset(count=40)
    for feature, outcome in zip(features, outcomes):
        # Deliberately encode the label in a feature: the report must say so.
        feature["warning_count"] = outcome["label"] * 100

    report = analyse(features, outcomes, provenance)

    assert "warning_count" in report.label_correlations
    assert abs(report.label_correlations["warning_count"]) > quality.STRONG_CORRELATION
    assert report.warnings


def test_split_counts_are_carried_into_the_report():
    features, outcomes, provenance = build_dataset()
    manifest = {
        "seed": 42,
        "realised_counts": {"train": 42, "validation": 9, "test": 9, "holdout": 0},
        "group_assignments": {},
        "usable": True,
        "warnings": [],
    }

    report = analyse(features, outcomes, provenance, split_manifest=manifest)

    assert report.splits["counts"]["train"] == 42
    assert report.splits["seed"] == 42


def test_report_serialises_to_a_plain_dictionary():
    report = analyse(*build_dataset())

    document = report.as_dict()

    assert document["status"] == report.status
    assert document["generated_at"] == GENERATED_AT
    assert "class_distribution" in document
