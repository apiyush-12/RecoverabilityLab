"""Leakage detection, run as a gate rather than a report.

Every export calls :func:`assert_no_leakage` before writing a feature
matrix, and the call raises. A warning in a report is not protection: by the
time anyone reads it the file is already on disk and may already have been
trained on.

Four distinct problems are checked, because they fail in different ways:

1. A forbidden column reached the matrix. The obvious case.
2. A permitted column *perfectly separates* the labels. The column may be
   innocent and the generator guilty -- for instance if every faulty backup
   were given a distinctive size. Either way the dataset cannot support the
   research claim, so it is reported loudly.
3. An identifier is acting as a predictor. A model that memorises backup ids
   scores well on a dataset where ids correlate with generation order.
4. A workload group spans two splits. Then the test set is not independent
   of the training set, and every reported metric is optimistic.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Iterable, Sequence

from app.research.schema import (
    FORBIDDEN_FEATURE_COLUMNS,
    FORBIDDEN_FEATURE_SUBSTRINGS,
    IDENTIFIER_COLUMNS,
    predictor_names,
)

# Columns allowed in features.csv despite matching a forbidden pattern,
# because they are traceability keys that the schema already excludes from
# model input.
ALLOWED_TRACE_COLUMNS = frozenset({"sample_id"})


class LeakageError(RuntimeError):
    """Raised when a feature matrix would carry outcome information."""


@dataclass
class LeakageReport:
    forbidden_columns: list[str] = field(default_factory=list)
    identifier_columns: list[str] = field(default_factory=list)
    perfectly_separating_columns: list[dict[str, Any]] = field(default_factory=list)
    group_overlap: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def fatal(self) -> bool:
        """Only structural problems are fatal.

        A perfectly separating feature is a research weakness, not a
        structural defect, and the right response is to publish it in the
        quality report rather than refuse to export the data.
        """
        return bool(self.forbidden_columns or self.identifier_columns or self.group_overlap)

    def as_dict(self) -> dict[str, Any]:
        return {
            "forbidden_columns": self.forbidden_columns,
            "identifier_columns_used_as_features": self.identifier_columns,
            "perfectly_separating_columns": self.perfectly_separating_columns,
            "group_overlap_between_splits": self.group_overlap,
            "warnings": self.warnings,
            "passed": not self.fatal,
        }


def _is_forbidden(column: str) -> bool:
    if column in ALLOWED_TRACE_COLUMNS:
        return False
    if column in FORBIDDEN_FEATURE_COLUMNS:
        return True
    lowered = column.lower()
    return any(token in lowered for token in FORBIDDEN_FEATURE_SUBSTRINGS)


def check_columns(columns: Iterable[str]) -> LeakageReport:
    """Check a proposed feature matrix's column list."""
    report = LeakageReport()
    approved = set(predictor_names())
    for column in columns:
        if column in ALLOWED_TRACE_COLUMNS:
            continue
        if _is_forbidden(column):
            report.forbidden_columns.append(column)
        elif column in IDENTIFIER_COLUMNS:
            report.identifier_columns.append(column)
    unknown = [
        column
        for column in columns
        if column not in approved
        and column not in ALLOWED_TRACE_COLUMNS
        and column not in report.forbidden_columns
        and column not in report.identifier_columns
    ]
    if unknown:
        # Not fatal: policy features legitimately live here. Surfaced so an
        # accidental extra column cannot pass unnoticed.
        report.warnings.append(
            "columns outside the approved predictor list are present and must be "
            f"handled deliberately by any consumer: {sorted(unknown)}"
        )
    return report


def find_perfect_separators(
    rows: Sequence[dict[str, Any]], labels: Sequence[int], columns: Iterable[str]
) -> list[dict[str, Any]]:
    """Columns whose value alone determines the label on every row.

    Only meaningful with both classes present and enough rows to be more
    than coincidence, so both conditions are required before anything is
    reported.
    """
    distinct_labels = set(labels)
    if len(rows) < 8 or len(distinct_labels) < 2:
        return []

    separators: list[dict[str, Any]] = []
    for column in columns:
        mapping: dict[Any, set[int]] = defaultdict(set)
        complete = True
        for row, label in zip(rows, labels):
            value = row.get(column)
            if value is None:
                complete = False
                break
            mapping[value].add(label)
        if not complete or len(mapping) < 2:
            continue
        if all(len(seen) == 1 for seen in mapping.values()):
            separators.append(
                {
                    "column": column,
                    "distinct_values": len(mapping),
                    "note": (
                        "this column alone predicts the label on every row; verify "
                        "the generator did not encode the fault in it"
                    ),
                }
            )
    return separators


def check_split_groups(splits: dict[str, Sequence[str]]) -> list[dict[str, Any]]:
    """Report any workload group appearing in more than one split."""
    membership: dict[str, list[str]] = defaultdict(list)
    for split_name, groups in splits.items():
        for group in set(groups):
            membership[group].append(split_name)
    return [
        {"group": group, "splits": sorted(names)}
        for group, names in sorted(membership.items())
        if len(names) > 1
    ]


def audit(
    *,
    columns: Sequence[str],
    rows: Sequence[dict[str, Any]] | None = None,
    labels: Sequence[int] | None = None,
    splits: dict[str, Sequence[str]] | None = None,
) -> LeakageReport:
    """Run every check that the supplied inputs make possible."""
    report = check_columns(columns)
    if rows is not None and labels is not None:
        candidates = [column for column in columns if column not in ALLOWED_TRACE_COLUMNS]
        report.perfectly_separating_columns = find_perfect_separators(
            rows, labels, candidates
        )
        if report.perfectly_separating_columns:
            report.warnings.append(
                "at least one feature separates the classes perfectly; treat any "
                "model accuracy on this dataset as unproven until that is explained"
            )
    if splits:
        report.group_overlap = check_split_groups(splits)
    return report


def assert_no_leakage(
    *,
    columns: Sequence[str],
    rows: Sequence[dict[str, Any]] | None = None,
    labels: Sequence[int] | None = None,
    splits: dict[str, Sequence[str]] | None = None,
) -> LeakageReport:
    """Audit and raise on a structural failure. Returns the report otherwise."""
    report = audit(columns=columns, rows=rows, labels=labels, splits=splits)
    if report.fatal:
        problems = []
        if report.forbidden_columns:
            problems.append(f"outcome or provenance columns {report.forbidden_columns}")
        if report.identifier_columns:
            problems.append(f"identifier columns {report.identifier_columns}")
        if report.group_overlap:
            problems.append(f"workload groups spanning splits {report.group_overlap}")
        raise LeakageError(
            "refusing to export a feature matrix that would leak the target: "
            + "; ".join(problems)
        )
    return report


__all__ = [
    "ALLOWED_TRACE_COLUMNS",
    "LeakageError",
    "LeakageReport",
    "assert_no_leakage",
    "audit",
    "check_columns",
    "check_split_groups",
    "find_perfect_separators",
]
