"""Test-only fixture datasets for the ML pipeline.

Everything this module produces is synthetic. It exists to prove that the
pipeline runs end to end, and nothing more. It is not a research dataset,
its numbers are not research results, and a model fitted on it is marked
FIXTURE so the registry will refuse to activate it.

The signal is planted deliberately: warnings, dependency mismatches and a
manifest object shortfall raise the chance of a positive label. A model
that learns this has learned the fixture, not recovery failure.
"""
from __future__ import annotations

import csv
import json
import random
from pathlib import Path
from typing import Any

from app.research.schema import (
    FEATURE_SCHEMA_VERSION,
    TARGET_COLUMN,
    deterministic_names,
    policy_names,
    predictor_names,
)

FIXTURE_MARKER = "TEST-ONLY FIXTURE. Not a research dataset."

BACKUP_METHODS = ("PG_DUMP", "PG_DUMP_CUSTOM")
DATABASE_TYPES = ("POSTGRESQL",)
CONSISTENCY_MODES = ("WRITE_PAUSED", "ONLINE")


def _row(rng: random.Random, index: int, group: str) -> tuple[dict[str, Any], int]:
    """One synthetic sample, and the label the planted signal implies."""
    warnings = rng.choices([0, 0, 0, 1, 2, 3], k=1)[0]
    mismatches = rng.choices([0, 0, 0, 1, 2], k=1)[0]
    expected_objects = rng.randint(20, 400)
    shortfall = rng.choices([0, 0, 0, 0, rng.randint(1, 12)], k=1)[0]
    manifest_objects = max(0, expected_objects - shortfall)
    schema_changed = rng.random() < 0.12

    # Tuned so positives are the minority, as restore failures are in
    # reality. A balanced fixture would let a useless model score well on
    # accuracy and would not exercise the minority-class paths.
    risk = (
        0.03
        + 0.09 * min(warnings, 3)
        + 0.10 * min(mismatches, 2)
        + (0.22 if shortfall else 0.0)
        + (0.05 if schema_changed else 0.0)
    )
    label = 1 if rng.random() < min(risk, 0.9) else 0

    features: dict[str, Any] = {
        "backup_size_bytes": rng.randint(5_000_000, 900_000_000),
        "database_size_bytes": rng.randint(2_000_000, 400_000_000),
        "object_storage_size_bytes": rng.randint(1_000_000, 500_000_000),
        "backup_duration_seconds": round(rng.uniform(4.0, 900.0), 2),
        "file_count": expected_objects,
        "warning_count": warnings,
        "backup_age_hours": round(rng.uniform(0.2, 720.0), 2),
        "size_change_pct": round(rng.uniform(-40.0, 80.0), 3),
        "file_count_change_pct": round(rng.uniform(-30.0, 60.0), 3),
        "backup_duration_change_pct": round(rng.uniform(-50.0, 120.0), 3),
        "backup_method": rng.choice(BACKUP_METHODS),
        "database_type": rng.choice(DATABASE_TYPES),
        "consistency_mode": rng.choice(CONSISTENCY_MODES),
        "previous_backup_count": rng.randint(0, 25),
        "previous_verification_count": rng.randint(0, 18),
        "previous_verification_failure_rate": round(rng.uniform(0.0, 0.6), 4),
        "hours_since_last_verification": round(rng.uniform(0.5, 1000.0), 2),
        "previous_backup_size_bytes": rng.randint(5_000_000, 900_000_000),
        "number_of_protected_services": rng.randint(1, 3),
        "expected_object_count": expected_objects,
        "manifest_object_count": manifest_objects,
        "application_schema_version": rng.choice(["1.0", "1.1", "2.0"]),
        "schema_version_changed": schema_changed,
        "dependency_metadata_mismatch_count": mismatches,
        # Policy features, written to the file whether or not a run selects them.
        "application_criticality": rng.choice(["LOW", "MEDIUM", "HIGH"]),
        "configured_rpo_minutes": rng.choice([15, 60, 240, 1440]),
        "configured_rto_minutes": rng.choice([30, 120, 480, 2880]),
    }
    return features, label


def build_fixture_dataset(
    directory: Path,
    *,
    rows: int = 160,
    groups: int = 32,
    seed: int = 7,
    min_positives: int = 26,
    with_test_split: bool = True,
    with_holdout: bool = False,
    schema_version: str = FEATURE_SCHEMA_VERSION,
) -> Path:
    """Write a complete fixture export, split by workload group.

    Splitting by group, not by row, mirrors the real pipeline: samples
    from one workload share a lineage, so letting them straddle a split
    would leak.
    """
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    rng = random.Random(seed)

    group_ids = [f"WG-{i:03d}" for i in range(groups)]
    samples: list[tuple[str, str, dict[str, Any], int]] = []
    for index in range(rows):
        group = group_ids[index % groups]
        features, label = _row(rng, index, group)
        samples.append((f"S-{index:04d}", group, features, label))

    # Guarantee enough positives for the configured training minimum, and
    # spread them across groups so no split ends up single-class. A topped
    # up row is given the planted signal as well, so the relationship the
    # fixture encodes stays consistent.
    wanted_positives = max(min_positives, 1)
    positive_ids = {sid for sid, _g, _f, lab in samples if lab == 1}
    if len(positive_ids) < wanted_positives:
        for position, (sample_id, _group, features, label) in enumerate(samples):
            if len(positive_ids) >= wanted_positives:
                break
            # Every third row, so the additions do not all land in one group.
            if label == 1 or position % 3:
                continue
            features["warning_count"] = 3
            features["dependency_metadata_mismatch_count"] = 2
            features["manifest_object_count"] = max(
                0, int(features["expected_object_count"]) - 5
            )
            positive_ids.add(sample_id)
        samples = [
            (sid, grp, feat, 1 if sid in positive_ids else lab)
            for sid, grp, feat, lab in samples
        ]

    # Group-disjoint splits.
    shuffled = list(group_ids)
    rng.shuffle(shuffled)
    if with_holdout:
        cuts = (0.50, 0.70, 0.88)
    else:
        cuts = (0.60, 0.80, 1.0)
    n = len(shuffled)
    train_groups = set(shuffled[: int(n * cuts[0])])
    validation_groups = set(shuffled[int(n * cuts[0]) : int(n * cuts[1])])
    test_groups = set(shuffled[int(n * cuts[1]) : int(n * cuts[2])])
    holdout_groups = set(shuffled[int(n * cuts[2]) :]) if with_holdout else set()

    feature_columns = ["sample_id", *predictor_names(), *policy_names()]
    with (directory / "features.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=feature_columns)
        writer.writeheader()
        for sample_id, _group, features, _label in samples:
            writer.writerow({"sample_id": sample_id, **features})

    with (directory / "outcomes.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=["sample_id", TARGET_COLUMN])
        writer.writeheader()
        for sample_id, _group, _features, label in samples:
            writer.writerow({"sample_id": sample_id, TARGET_COLUMN: label})

    with (directory / "provenance.jsonl").open("w", encoding="utf-8") as handle:
        for sample_id, group, _features, _label in samples:
            handle.write(
                json.dumps(
                    {
                        "sample_id": sample_id,
                        "workload_group_id": group,
                        "source": FIXTURE_MARKER,
                    }
                )
                + "\n"
            )

    rule_names = deterministic_names()
    with (directory / "deterministic_rules.csv").open(
        "w", newline="", encoding="utf-8"
    ) as handle:
        writer = csv.DictWriter(handle, fieldnames=["sample_id", *rule_names])
        writer.writeheader()
        for sample_id, _group, features, _label in samples:
            short = int(features["manifest_object_count"]) < int(
                features["expected_object_count"]
            )
            flags = {name: False for name in rule_names}
            if "rule_artifact_missing" in flags:
                flags["rule_artifact_missing"] = short
            if "rule_any_finding" in flags:
                flags["rule_any_finding"] = short
            writer.writerow({"sample_id": sample_id, **flags})

    def _write_split(filename: str, wanted: set[str]) -> list[str]:
        ids = [sid for sid, grp, _f, _l in samples if grp in wanted]
        if not ids:
            return []
        columns = [*feature_columns, TARGET_COLUMN]
        by_id = {sid: (feat, lab) for sid, _g, feat, lab in samples}
        with (directory / filename).open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=columns)
            writer.writeheader()
            for sample_id in ids:
                features, label = by_id[sample_id]
                writer.writerow(
                    {"sample_id": sample_id, **features, TARGET_COLUMN: label}
                )
        return ids

    train_ids = _write_split("train.csv", train_groups)
    validation_ids = _write_split("validation.csv", validation_groups)
    test_ids = _write_split("test.csv", test_groups) if with_test_split else []
    holdout_ids = _write_split("holdout.csv", holdout_groups) if with_holdout else []

    (directory / "schema.json").write_text(
        json.dumps(
            {
                "feature_schema_version": schema_version,
                "predictors": predictor_names(),
                "policy_features": policy_names(),
                "target": TARGET_COLUMN,
                "fixture": True,
                "note": FIXTURE_MARKER,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    (directory / "split_manifest.json").write_text(
        json.dumps(
            {
                "strategy": "grouped_by_workload",
                "group_column": "workload_group_id",
                "counts": {
                    "train": len(train_ids),
                    "validation": len(validation_ids),
                    "test": len(test_ids),
                    "holdout": len(holdout_ids),
                },
                "fixture": True,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    (directory / "dataset_report.json").write_text(
        json.dumps(
            {
                "totals": {"included_samples": len(samples)},
                "fixture": True,
                "note": FIXTURE_MARKER,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    return directory


def load_fixture(directory: Path, **kwargs: Any):
    """Load a fixture export, always marked as non-research data."""
    from app.ml.dataset import load_from_directory

    kwargs.setdefault("dataset_version", "fixture-v1")
    return load_from_directory(directory, is_research_data=False, **kwargs)


__all__ = ["FIXTURE_MARKER", "build_fixture_dataset", "load_fixture"]
