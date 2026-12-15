"""Group-aware splitting tests: reproducibility and no group overlap."""
from __future__ import annotations

import pytest

from app.models.enums import (
    SCENARIO_CORRUPTED_BACKUP_ARTIFACT,
    SCENARIO_HEALTHY,
    SPLIT_HOLDOUT,
    SPLIT_TEST,
    SPLIT_TRAIN,
    SPLIT_VALIDATION,
    WORKLOAD_LARGE,
    WORKLOAD_SMALL,
)
from app.research import splitting


def build_rows(group_count: int = 12, per_group: int = 4) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for group in range(group_count):
        for index in range(per_group):
            rows.append(
                {
                    "sample_id": f"RS-0001-{group:02d}{index:02d}",
                    "workload_group_id": f"G-{group:03d}",
                    "label": 1 if index % 2 else 0,
                    "scenario_type": (
                        SCENARIO_CORRUPTED_BACKUP_ARTIFACT if index % 2 else SCENARIO_HEALTHY
                    ),
                    "workload_profile": WORKLOAD_LARGE if group % 4 == 0 else WORKLOAD_SMALL,
                }
            )
    return rows


def test_no_workload_group_spans_two_splits():
    result = splitting.split_dataset(build_rows(), seed=7)

    by_group: dict[str, set[str]] = {}
    for row in build_rows():
        split = result.assignments[row["sample_id"]]
        by_group.setdefault(row["workload_group_id"], set()).add(split)

    assert all(len(splits) == 1 for splits in by_group.values())
    assert result.usable is True


def test_every_row_is_assigned_exactly_once():
    rows = build_rows()
    result = splitting.split_dataset(rows, seed=7)

    assert set(result.assignments) == {row["sample_id"] for row in rows}
    assert sum(result.counts.values()) == len(rows)


def test_the_same_seed_reproduces_the_same_split():
    rows = build_rows()

    first = splitting.split_dataset(rows, seed=20260101)
    second = splitting.split_dataset(rows, seed=20260101)

    assert first.assignments == second.assignments
    assert first.group_assignments == second.group_assignments


def test_row_order_does_not_change_the_split():
    rows = build_rows()
    shuffled = list(reversed(rows))

    first = splitting.split_dataset(rows, seed=99)
    second = splitting.split_dataset(shuffled, seed=99)

    assert first.group_assignments == second.group_assignments


def test_a_different_seed_can_change_the_split():
    rows = build_rows(group_count=20)

    first = splitting.split_dataset(rows, seed=1)
    second = splitting.split_dataset(rows, seed=2)

    assert first.group_assignments != second.group_assignments


def test_holdout_by_scenario_type_takes_whole_groups():
    # Only groups 0, 3, 6, 9 carry the held-out scenario type.
    rows = []
    for group in range(12):
        held = group % 3 == 0
        for index in range(4):
            rows.append(
                {
                    "sample_id": f"RS-0002-{group:02d}{index:02d}",
                    "workload_group_id": f"G-{group:03d}",
                    "label": index % 2,
                    "scenario_type": (
                        SCENARIO_CORRUPTED_BACKUP_ARTIFACT if held else SCENARIO_HEALTHY
                    ),
                    "workload_profile": WORKLOAD_SMALL,
                }
            )

    result = splitting.split_dataset(
        rows, seed=5, holdout_scenario_types=[SCENARIO_CORRUPTED_BACKUP_ARTIFACT]
    )

    held_groups = {
        group for group, split in result.group_assignments.items() if split == SPLIT_HOLDOUT
    }
    assert held_groups == {"G-000", "G-003", "G-006", "G-009"}
    assert result.held_out_scenario_types == [SCENARIO_CORRUPTED_BACKUP_ARTIFACT]
    assert result.counts[SPLIT_TRAIN] > 0


def test_reserving_every_group_by_scenario_type_is_rejected():
    # In the standard fixture every group contains the type, so nothing is
    # left to train on: that must be an error, not a silent empty train set.
    with pytest.raises(splitting.SplitError):
        splitting.split_dataset(
            build_rows(), seed=5, holdout_scenario_types=[SCENARIO_CORRUPTED_BACKUP_ARTIFACT]
        )


def test_holdout_by_workload_profile_leaves_the_rest_trainable():
    rows = build_rows()

    result = splitting.split_dataset(
        rows, seed=5, holdout_workload_profiles=[WORKLOAD_LARGE]
    )

    held = {group for group, split in result.group_assignments.items() if split == SPLIT_HOLDOUT}
    assert held == {"G-000", "G-004", "G-008"}
    assert result.counts[SPLIT_TRAIN] > 0


def test_reserving_every_group_for_holdout_is_rejected():
    rows = build_rows()

    with pytest.raises(splitting.SplitError):
        splitting.split_dataset(
            rows,
            seed=5,
            holdout_workload_profiles=[WORKLOAD_SMALL, WORKLOAD_LARGE],
        )


def test_ratios_that_do_not_sum_to_one_are_rejected():
    with pytest.raises(splitting.SplitError):
        splitting.split_dataset(
            build_rows(), ratios={SPLIT_TRAIN: 0.5, SPLIT_VALIDATION: 0.2, SPLIT_TEST: 0.2}
        )


def test_too_few_groups_is_flagged_rather_than_split_silently():
    rows = build_rows(group_count=3, per_group=2)

    result = splitting.split_dataset(rows, seed=3)

    assert result.usable is False
    assert any("group" in warning.lower() for warning in result.warnings)


def test_rows_without_a_group_become_singleton_groups():
    rows = [
        {"sample_id": "A", "label": 0, "workload_group_id": None},
        {"sample_id": "B", "label": 1, "workload_group_id": None},
    ]

    groups = splitting.summarise_groups(rows)

    assert len(groups) == 2
    assert all(summary.size == 1 for summary in groups.values())


def test_groups_by_split_inverts_the_assignment():
    result = splitting.split_dataset(build_rows(), seed=7)

    mapping = splitting.groups_by_split(result)

    assert set(mapping) <= {SPLIT_TRAIN, SPLIT_VALIDATION, SPLIT_TEST, SPLIT_HOLDOUT}
    flattened = [group for groups in mapping.values() for group in groups]
    assert len(flattened) == len(set(flattened))


def test_manifest_records_the_seed_and_the_group_column():
    result = splitting.split_dataset(build_rows(), seed=7)

    manifest = result.manifest("v-test")

    assert manifest["seed"] == 7
    assert manifest["group_column"] == "workload_group_id"
    assert manifest["dataset_version"] == "v-test"
