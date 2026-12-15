"""Dataset quality analysis, written to expose weaknesses.

The useful output of this module is the warning list, not the counts. A
dataset of 200 rows drawn from four workloads, with one class making up 90%
of it and a feature that separates the labels perfectly, is not a good
dataset no matter how cleanly it exports -- and the only thing standing
between that dataset and a confident-looking result in Phase 5 is a report
that says so plainly.

So nothing here rebalances, imputes or drops anything. Resampling, if it
ever happens, belongs inside a training fold after splitting, never in the
dataset on disk.

Implemented on the standard library rather than pandas: the computations are
counts, means and a correlation, and a dependency the container does not
otherwise need is not worth a slightly shorter function.
"""
from __future__ import annotations

import math
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Any, Sequence

from app.research.schema import (
    FEATURE_SCHEMA_VERSION,
    PREDICTOR_FEATURES,
    POLICY_FEATURES,
    predictor_names,
)

# A class share outside this band is flagged. Imbalance is not a defect in
# itself -- unrecoverable backups really are the minority in practice -- but
# it changes which metrics mean anything.
BALANCED_LOWER = 0.20
BALANCED_UPPER = 0.80
HIGH_MISSING_THRESHOLD = 0.60
MIN_GROUPS_RECOMMENDED = 10
MIN_ROWS_RECOMMENDED = 50
STRONG_CORRELATION = 0.95


@dataclass
class QualityReport:
    generated_at: str
    feature_schema_version: str = FEATURE_SCHEMA_VERSION
    totals: dict[str, Any] = field(default_factory=dict)
    class_distribution: dict[str, int] = field(default_factory=dict)
    failure_categories: dict[str, int] = field(default_factory=dict)
    scenario_types: dict[str, int] = field(default_factory=dict)
    workload_profiles: dict[str, int] = field(default_factory=dict)
    exclusions: dict[str, int] = field(default_factory=dict)
    missing_values: dict[str, dict[str, Any]] = field(default_factory=dict)
    invalid_values: dict[str, list[str]] = field(default_factory=dict)
    duplicates: list[dict[str, Any]] = field(default_factory=list)
    numeric_distributions: dict[str, dict[str, Any]] = field(default_factory=dict)
    label_correlations: dict[str, float] = field(default_factory=dict)
    expectation_mismatches: list[dict[str, Any]] = field(default_factory=list)
    splits: dict[str, Any] = field(default_factory=dict)
    leakage: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    status: str = "UNKNOWN"

    def as_dict(self) -> dict[str, Any]:
        return {
            "generated_at": self.generated_at,
            "feature_schema_version": self.feature_schema_version,
            "status": self.status,
            "totals": self.totals,
            "class_distribution": self.class_distribution,
            "failure_category_distribution": self.failure_categories,
            "scenario_type_distribution": self.scenario_types,
            "workload_profile_distribution": self.workload_profiles,
            "exclusion_reasons": self.exclusions,
            "missing_values": self.missing_values,
            "invalid_values": self.invalid_values,
            "duplicate_samples": self.duplicates,
            "numeric_distributions": self.numeric_distributions,
            "label_correlations": self.label_correlations,
            "expected_versus_actual_mismatches": self.expectation_mismatches,
            "splits": self.splits,
            "leakage": self.leakage,
            "warnings": self.warnings,
        }


def _mean(values: Sequence[float]) -> float | None:
    return sum(values) / len(values) if values else None


def _stdev(values: Sequence[float], mean: float) -> float:
    if len(values) < 2:
        return 0.0
    return math.sqrt(sum((value - mean) ** 2 for value in values) / (len(values) - 1))


def _quantile(sorted_values: Sequence[float], fraction: float) -> float:
    if not sorted_values:
        return 0.0
    position = fraction * (len(sorted_values) - 1)
    low = math.floor(position)
    high = math.ceil(position)
    if low == high:
        return float(sorted_values[int(position)])
    weight = position - low
    return float(sorted_values[low] * (1 - weight) + sorted_values[high] * weight)


def point_biserial(values: Sequence[float], labels: Sequence[int]) -> float | None:
    """Correlation between a numeric feature and the binary label.

    Returns None when it is undefined -- a constant feature or a single
    class. A zero would be a claim of independence that the data does not
    support.
    """
    pairs = [
        (float(value), int(label))
        for value, label in zip(values, labels)
        if value is not None
    ]
    if len(pairs) < 3:
        return None
    xs = [value for value, _ in pairs]
    ys = [float(label) for _, label in pairs]
    mean_x, mean_y = _mean(xs), _mean(ys)
    sd_x, sd_y = _stdev(xs, mean_x), _stdev(ys, mean_y)
    if sd_x == 0 or sd_y == 0:
        return None
    covariance = sum(
        (x - mean_x) * (y - mean_y) for x, y in zip(xs, ys)
    ) / (len(pairs) - 1)
    return round(covariance / (sd_x * sd_y), 6)


def analyse(
    *,
    feature_rows: Sequence[dict[str, Any]],
    outcome_rows: Sequence[dict[str, Any]],
    provenance_rows: Sequence[dict[str, Any]],
    excluded_rows: Sequence[dict[str, Any]],
    generated_at: str,
    split_manifest: dict[str, Any] | None = None,
    leakage: dict[str, Any] | None = None,
    generation_duration_seconds: float | None = None,
    scenario_counts: dict[str, int] | None = None,
) -> QualityReport:
    """Build the full quality report from the exported rows."""
    report = QualityReport(generated_at=generated_at)
    labels = [int(row["label"]) for row in outcome_rows]

    report.totals = {
        "total_generated_scenarios": (scenario_counts or {}).get("total", len(feature_rows)),
        "included_samples": len(feature_rows),
        "excluded_samples": len(excluded_rows),
        "feature_count": len(predictor_names()),
        "policy_feature_count": len(POLICY_FEATURES),
        "independent_workload_groups": len(
            {row.get("workload_group_id") for row in provenance_rows if row.get("workload_group_id")}
        ),
        "generation_duration_seconds": generation_duration_seconds,
    }

    counts = Counter(labels)
    report.class_distribution = {
        "healthy_label_0": counts.get(0, 0),
        "failed_label_1": counts.get(1, 0),
    }
    report.failure_categories = dict(
        Counter(row.get("failure_category") or "none" for row in outcome_rows)
    )
    report.scenario_types = dict(
        Counter(row.get("scenario_type") or "unknown" for row in provenance_rows)
    )
    report.workload_profiles = dict(
        Counter(row.get("workload_profile") or "unknown" for row in provenance_rows)
    )
    report.exclusions = dict(
        Counter(row.get("exclusion_reason") or "unspecified" for row in excluded_rows)
    )

    # --- missing, invalid and duplicate ------------------------------------
    total = len(feature_rows) or 1
    for spec in (*PREDICTOR_FEATURES, *POLICY_FEATURES):
        missing = sum(1 for row in feature_rows if row.get(spec.name) is None)
        report.missing_values[spec.name] = {
            "missing": missing,
            "share": round(missing / total, 4),
            "nullable_by_design": spec.nullable,
        }
        if missing and not spec.nullable:
            report.invalid_values.setdefault(spec.name, []).append(
                f"{missing} null value(s) in a feature declared non-nullable"
            )
        if missing / total > HIGH_MISSING_THRESHOLD:
            report.warnings.append(
                f"feature '{spec.name}' is missing in "
                f"{round(missing / total * 100)}% of rows"
            )

    for spec in PREDICTOR_FEATURES:
        if spec.kind != "numeric":
            continue
        bad = [
            str(row.get("sample_id"))
            for row in feature_rows
            if isinstance(row.get(spec.name), (int, float))
            and not math.isfinite(float(row[spec.name]))
        ]
        if bad:
            report.invalid_values.setdefault(spec.name, []).append(
                f"non-finite value(s) in samples {bad[:10]}"
            )

    report.duplicates = _duplicate_samples(feature_rows)
    if report.duplicates:
        report.warnings.append(
            f"{len(report.duplicates)} group(s) of samples share identical feature "
            "vectors; near-duplicate workloads inflate apparent performance"
        )

    # --- distributions and correlations ------------------------------------
    for spec in PREDICTOR_FEATURES:
        if spec.kind != "numeric":
            continue
        values = [
            float(row[spec.name])
            for row in feature_rows
            if isinstance(row.get(spec.name), (int, float))
            and math.isfinite(float(row[spec.name]))
        ]
        if not values:
            continue
        ordered = sorted(values)
        mean = _mean(values)
        report.numeric_distributions[spec.name] = {
            "count": len(values),
            "min": ordered[0],
            "p25": _quantile(ordered, 0.25),
            "median": _quantile(ordered, 0.50),
            "p75": _quantile(ordered, 0.75),
            "max": ordered[-1],
            "mean": round(mean, 6),
            "stdev": round(_stdev(values, mean), 6),
        }
        aligned_labels = [
            int(outcome["label"])
            for feature, outcome in zip(feature_rows, outcome_rows)
            if isinstance(feature.get(spec.name), (int, float))
            and math.isfinite(float(feature[spec.name]))
        ]
        correlation = point_biserial(values, aligned_labels)
        if correlation is not None:
            report.label_correlations[spec.name] = correlation
            if abs(correlation) >= STRONG_CORRELATION:
                report.warnings.append(
                    f"feature '{spec.name}' correlates with the label at "
                    f"{correlation:+.3f}; check that generation did not encode the "
                    "fault in it"
                )

    # --- expectation mismatches ---------------------------------------------
    for row in provenance_rows:
        expected = row.get("expected_outcome")
        actual = row.get("actual_outcome")
        if expected and actual and expected != actual:
            report.expectation_mismatches.append(
                {
                    "sample_id": row.get("sample_id"),
                    "scenario_id": row.get("scenario_id"),
                    "scenario_type": row.get("scenario_type"),
                    "expected_outcome": expected,
                    "actual_outcome": actual,
                }
            )
    if report.expectation_mismatches:
        report.warnings.append(
            f"{len(report.expectation_mismatches)} scenario(s) did not produce the "
            "outcome their injected fault predicted; investigate before treating "
            "the scenario definitions as validated"
        )

    # --- structural warnings -------------------------------------------------
    if split_manifest:
        report.splits = {
            "counts": split_manifest.get("realised_counts", {}),
            "group_counts": split_manifest.get("realised_group_counts", {}),
            "class_distribution": split_manifest.get("class_distribution", {}),
            "seed": split_manifest.get("seed"),
            "strategy": split_manifest.get("strategy"),
            "usable": split_manifest.get("usable"),
        }
        report.warnings.extend(split_manifest.get("warnings", []))
    if leakage:
        report.leakage = leakage
        report.warnings.extend(leakage.get("warnings", []))
        if leakage.get("group_overlap_between_splits"):
            report.warnings.append(
                "workload groups appear in more than one split; the test set is not "
                "independent of training"
            )

    present_classes = [name for name, count in report.class_distribution.items() if count]
    if len(present_classes) < 2:
        report.warnings.append(
            "only one target class is present; this dataset cannot support "
            "supervised restore-failure prediction"
        )
    elif len(feature_rows):
        positive_share = report.class_distribution["failed_label_1"] / len(feature_rows)
        if not BALANCED_LOWER <= positive_share <= BALANCED_UPPER:
            report.warnings.append(
                f"class imbalance: {positive_share:.1%} of rows are confirmed "
                "failures. Report precision, recall and the budgeted-detection "
                "metric rather than accuracy."
            )

    groups = report.totals["independent_workload_groups"]
    if groups < MIN_GROUPS_RECOMMENDED:
        report.warnings.append(
            f"only {groups} independent workload group(s); results from this "
            "dataset describe these workloads, not backup recoverability in general"
        )
    if len(feature_rows) < MIN_ROWS_RECOMMENDED:
        report.warnings.append(
            f"only {len(feature_rows)} usable sample(s); treat any measured "
            "performance as a pipeline smoke test rather than a result"
        )

    report.status = _status(report)
    return report


def _duplicate_samples(rows: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Samples whose entire feature vector is identical."""
    buckets: dict[tuple, list[str]] = defaultdict(list)
    names = predictor_names()
    for row in rows:
        key = tuple(row.get(name) for name in names)
        buckets[key].append(str(row.get("sample_id")))
    return [
        {"sample_ids": sample_ids, "count": len(sample_ids)}
        for sample_ids in buckets.values()
        if len(sample_ids) > 1
    ]


def _status(report: QualityReport) -> str:
    if report.leakage and report.leakage.get("passed") is False:
        return "UNUSABLE"
    if report.class_distribution.get("healthy_label_0", 0) == 0:
        return "UNUSABLE"
    if report.class_distribution.get("failed_label_1", 0) == 0:
        return "UNUSABLE"
    if report.invalid_values:
        return "WARNING"
    return "WARNING" if report.warnings else "OK"


__all__ = ["QualityReport", "analyse", "point_biserial"]
