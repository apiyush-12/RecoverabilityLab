"""Group-aware, reproducible dataset splitting.

A row-level random split would be close to worthless here. Scenarios derived
from the same generated workload share almost all of their features, and a
corrupted variant shares its source recovery point with the healthy original.
Split those at random and the test set contains near-duplicates of training
rows, so every reported metric is optimistic and the amount of optimism is
unknowable.

So the unit of splitting is the **workload group**, and a group lands
entirely in one split. That costs precision -- group sizes are lumpy, so the
realised ratios drift from 70/15/15 -- and the realised counts are reported
rather than the requested ones.

An optional holdout reserves whole fault categories or workload profiles
that never appear in training, which is what a later generalisation or
uncertainty experiment needs: a model's confidence on a failure mode it has
seen is a different question from its confidence on one it has not.
"""
from __future__ import annotations

import random
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Iterable, Sequence

from app.models.enums import SPLIT_HOLDOUT, SPLIT_TEST, SPLIT_TRAIN, SPLIT_VALIDATION

DEFAULT_RATIOS = {SPLIT_TRAIN: 0.70, SPLIT_VALIDATION: 0.15, SPLIT_TEST: 0.15}

# Below this many independent groups a three-way split cannot be meaningful,
# whatever the row count. Reported as a limitation instead of being hidden.
MIN_GROUPS_FOR_SPLIT = 6


class SplitError(ValueError):
    """Raised when a valid split cannot be produced."""


@dataclass
class GroupSummary:
    group_id: str
    sample_ids: list[str] = field(default_factory=list)
    labels: list[int] = field(default_factory=list)
    scenario_types: set[str] = field(default_factory=set)
    workload_profiles: set[str] = field(default_factory=set)

    @property
    def size(self) -> int:
        return len(self.sample_ids)

    @property
    def positives(self) -> int:
        return sum(1 for label in self.labels if label == 1)


@dataclass
class SplitResult:
    assignments: dict[str, str]  # sample_id -> split name
    group_assignments: dict[str, str]  # group_id -> split name
    seed: int
    strategy: str
    counts: dict[str, int]
    class_distribution: dict[str, dict[str, int]]
    group_counts: dict[str, int]
    held_out_scenario_types: list[str]
    held_out_workload_profiles: list[str]
    warnings: list[str] = field(default_factory=list)
    usable: bool = True

    def manifest(self, dataset_version: str) -> dict[str, Any]:
        return {
            "dataset_version": dataset_version,
            "seed": self.seed,
            "strategy": self.strategy,
            "group_column": "workload_group_id",
            "requested_ratios": DEFAULT_RATIOS,
            "realised_counts": self.counts,
            "realised_group_counts": self.group_counts,
            "class_distribution": self.class_distribution,
            "held_out_scenario_types": self.held_out_scenario_types,
            "held_out_workload_profiles": self.held_out_workload_profiles,
            "group_assignments": self.group_assignments,
            "usable": self.usable,
            "warnings": self.warnings,
            "notes": [
                "Groups are assigned whole, so realised ratios differ from the "
                "requested ones. The realised counts above are the truth.",
                "No workload group appears in more than one split; this is "
                "asserted before the split is accepted.",
            ],
        }


def summarise_groups(rows: Iterable[dict[str, Any]]) -> dict[str, GroupSummary]:
    """Collect rows into their workload groups.

    A row with no group id gets a singleton group of its own, which is the
    conservative reading: unknown relatedness is treated as unrelated, and
    the group count makes the weakness visible.
    """
    groups: dict[str, GroupSummary] = {}
    for row in rows:
        group_id = row.get("workload_group_id") or f"ungrouped:{row['sample_id']}"
        summary = groups.setdefault(group_id, GroupSummary(group_id=group_id))
        summary.sample_ids.append(row["sample_id"])
        summary.labels.append(int(row["label"]))
        if row.get("scenario_type"):
            summary.scenario_types.add(row["scenario_type"])
        if row.get("workload_profile"):
            summary.workload_profiles.add(row["workload_profile"])
    return groups


def _target_counts(total: int, ratios: dict[str, float]) -> dict[str, float]:
    return {name: total * ratio for name, ratio in ratios.items()}


def split_dataset(
    rows: Sequence[dict[str, Any]],
    *,
    seed: int = 42,
    ratios: dict[str, float] | None = None,
    holdout_scenario_types: Sequence[str] = (),
    holdout_workload_profiles: Sequence[str] = (),
) -> SplitResult:
    """Assign every row to a split, keeping each workload group intact.

    Each row must carry ``sample_id``, ``label`` and ideally
    ``workload_group_id``, ``scenario_type`` and ``workload_profile``.
    """
    ratios = ratios or DEFAULT_RATIOS
    total_ratio = sum(ratios.values())
    if abs(total_ratio - 1.0) > 1e-6:
        raise SplitError(f"split ratios must sum to 1.0, got {total_ratio}")

    groups = summarise_groups(rows)
    warnings: list[str] = []

    held_types = {value for value in holdout_scenario_types if value}
    held_profiles = {value for value in holdout_workload_profiles if value}

    group_assignments: dict[str, str] = {}
    remaining: list[GroupSummary] = []
    for summary in groups.values():
        if (summary.scenario_types & held_types) or (summary.workload_profiles & held_profiles):
            group_assignments[summary.group_id] = SPLIT_HOLDOUT
        else:
            remaining.append(summary)

    if not remaining:
        raise SplitError(
            "every workload group was reserved for the holdout set; nothing is left "
            "to train, validate or test on"
        )

    # Deterministic ordering first, then a seeded shuffle, so the result
    # depends on the seed and not on dictionary iteration order.
    remaining.sort(key=lambda summary: summary.group_id)
    rng = random.Random(seed)
    rng.shuffle(remaining)
    # Largest groups first: placing the lumpy ones while there is room to
    # absorb them keeps the realised ratios closer to the requested ones.
    remaining.sort(key=lambda summary: summary.size, reverse=True)

    assignable_rows = sum(summary.size for summary in remaining)
    targets = _target_counts(assignable_rows, ratios)
    placed: dict[str, int] = {name: 0 for name in ratios}
    positives: dict[str, int] = {name: 0 for name in ratios}

    for summary in remaining:
        # Pick the split furthest below its target, breaking ties toward the
        # split holding fewer positives so a rare class is not concentrated.
        choice = min(
            ratios,
            key=lambda name: (
                (placed[name] + summary.size) - targets[name],
                positives[name],
                name,
            ),
        )
        group_assignments[summary.group_id] = choice
        placed[choice] += summary.size
        positives[choice] += summary.positives

    assignments: dict[str, str] = {}
    for summary in groups.values():
        split_name = group_assignments[summary.group_id]
        for sample_id in summary.sample_ids:
            assignments[sample_id] = split_name

    counts: dict[str, int] = defaultdict(int)
    class_distribution: dict[str, dict[str, int]] = defaultdict(lambda: {"0": 0, "1": 0})
    for row in rows:
        split_name = assignments[row["sample_id"]]
        counts[split_name] += 1
        class_distribution[split_name][str(int(row["label"]))] += 1

    group_counts: dict[str, int] = defaultdict(int)
    for split_name in group_assignments.values():
        group_counts[split_name] += 1

    usable = True
    if len(groups) < MIN_GROUPS_FOR_SPLIT:
        usable = False
        warnings.append(
            f"only {len(groups)} independent workload group(s); at least "
            f"{MIN_GROUPS_FOR_SPLIT} are needed before a three-way split means "
            "anything. The split below is recorded for completeness, not for "
            "drawing conclusions from."
        )
    for required in (SPLIT_TRAIN, SPLIT_VALIDATION, SPLIT_TEST):
        if counts.get(required, 0) == 0:
            usable = False
            warnings.append(f"the {required} split is empty")
    for name, distribution in class_distribution.items():
        if name == SPLIT_HOLDOUT:
            continue
        if distribution["0"] == 0 or distribution["1"] == 0:
            warnings.append(
                f"the {name} split contains only one class "
                f"({distribution['0']} healthy, {distribution['1']} failed)"
            )

    overlap = _group_overlap(group_assignments)
    if overlap:  # pragma: no cover - structurally impossible, asserted anyway
        raise SplitError(f"a workload group was assigned to several splits: {overlap}")

    return SplitResult(
        assignments=assignments,
        group_assignments=group_assignments,
        seed=seed,
        strategy="grouped_by_workload_lineage",
        counts=dict(counts),
        class_distribution={name: dict(value) for name, value in class_distribution.items()},
        group_counts=dict(group_counts),
        held_out_scenario_types=sorted(held_types),
        held_out_workload_profiles=sorted(held_profiles),
        warnings=warnings,
        usable=usable,
    )


def _group_overlap(group_assignments: dict[str, str]) -> list[str]:
    """A dict cannot hold a group twice; kept as an explicit guard."""
    seen: dict[str, set[str]] = defaultdict(set)
    for group, split_name in group_assignments.items():
        seen[group].add(split_name)
    return [group for group, names in seen.items() if len(names) > 1]


def groups_by_split(result: SplitResult) -> dict[str, list[str]]:
    mapping: dict[str, list[str]] = defaultdict(list)
    for group, split_name in result.group_assignments.items():
        mapping[split_name].append(group)
    return dict(mapping)


__all__ = [
    "DEFAULT_RATIOS",
    "MIN_GROUPS_FOR_SPLIT",
    "GroupSummary",
    "SplitError",
    "SplitResult",
    "groups_by_split",
    "split_dataset",
    "summarise_groups",
]
