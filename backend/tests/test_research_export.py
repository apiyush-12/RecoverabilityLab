"""Dataset export tests: files, versioning, and the leakage gate.

The rows here come from unit-test fixtures, not from executed backups. They
exercise the export machinery only; they are not research evidence.
"""
from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest

from app.models import DatasetVersion
from app.models.enums import (
    FAILURE_CHECKSUM_MISMATCH,
    FAILURE_INFRA_RECOVERY_DATABASE,
    RESEARCH_SCENARIO_FAILED,
    SCENARIO_CORRUPTED_BACKUP_ARTIFACT,
    SCENARIO_HEALTHY,
    VERIFICATION_ERROR,
    VERIFICATION_FAILED,
    VERIFICATION_PASSED,
    WORKLOAD_SMALL,
)
from app.research import export, features, leakage, schema
from tests.research_helpers import (
    BASE_TIME,
    make_application,
    make_backup,
    make_run,
    make_scenario,
    make_verification,
    manifest_for,
    minutes,
)


@pytest.fixture(autouse=True)
def research_data_dir(tmp_path, monkeypatch):
    """Keep every export inside the test's own temporary directory."""
    monkeypatch.setattr(export, "dataset_root", lambda: Path(tmp_path) / "datasets")
    return Path(tmp_path) / "datasets"


@pytest.fixture()
def populated_run(db_session):
    """Twelve scenarios across six workload groups, plus two excluded cases."""
    make_application(db_session)
    make_run(db_session, "RR-0001", seed=42)

    sequence = 0
    for group in range(6):
        for index in range(2):
            faulty = index == 1
            backup_id = f"BK-RSC-{group}{index}"
            backup = make_backup(
                db_session,
                backup_id,
                started_at=BASE_TIME + minutes(sequence * 10),
                completed_at=BASE_TIME + minutes(sequence * 10 + 2),
                total_size_bytes=10_000 + sequence * 250,
                file_count=10 + sequence,
            )
            verification = make_verification(
                db_session,
                f"VR-{group}{index}",
                backup,
                status=VERIFICATION_FAILED if faulty else VERIFICATION_PASSED,
                failure_category=FAILURE_CHECKSUM_MISMATCH if faulty else None,
                queued_at=BASE_TIME + minutes(sequence * 10 + 5),
                started_at=BASE_TIME + minutes(sequence * 10 + 6),
                completed_at=BASE_TIME + minutes(sequence * 10 + 9),
            )
            make_scenario(
                db_session,
                f"RS-0001-{sequence:04d}",
                sequence=sequence,
                workload_group_id=f"G-{group:03d}",
                workload_profile=WORKLOAD_SMALL,
                scenario_type=(
                    SCENARIO_CORRUPTED_BACKUP_ARTIFACT if faulty else SCENARIO_HEALTHY
                ),
                fault_severity="HIGH" if faulty else "NONE",
                generation_seed=1000 + sequence,
                expected_outcome=VERIFICATION_FAILED if faulty else VERIFICATION_PASSED,
                backup_id=backup_id,
                actual_outcome=VERIFICATION_FAILED if faulty else VERIFICATION_PASSED,
                outcome_matched_expectation=True,
                verification_id=verification.verification_id,
            )
            features.capture_snapshot(
                db_session,
                backup,
                verification_id=verification.verification_id,
                scenario_id=f"RS-0001-{sequence:04d}",
                as_of=BASE_TIME + minutes(sequence * 10 + 3),
                manifest=manifest_for(backup),
            )
            sequence += 1

    # An infrastructure error: must be excluded, never labelled.
    infra_backup = make_backup(db_session, "BK-RSC-INFRA")
    infra_run = make_verification(
        db_session,
        "VR-INFRA",
        infra_backup,
        status=VERIFICATION_ERROR,
        failure_category=FAILURE_INFRA_RECOVERY_DATABASE,
    )
    features.capture_snapshot(
        db_session,
        infra_backup,
        verification_id=infra_run.verification_id,
        as_of=BASE_TIME + minutes(1),
        manifest=manifest_for(infra_backup),
    )
    make_scenario(
        db_session,
        "RS-0001-9000",
        sequence=900,
        workload_group_id="G-900",
        backup_id="BK-RSC-INFRA",
        verification_id="VR-INFRA",
        actual_outcome=VERIFICATION_ERROR,
    )

    # A scenario that never completed: also excluded.
    make_scenario(
        db_session,
        "RS-0001-9001",
        sequence=901,
        workload_group_id="G-901",
        status=RESEARCH_SCENARIO_FAILED,
        error_message="workload generation failed",
    )
    db_session.commit()
    return "RR-0001"


# ---------------------------------------------------------------------------
# build()
# ---------------------------------------------------------------------------


def test_build_labels_real_outcomes_and_excludes_the_rest(db_session, populated_run):
    built = export.build(db_session, run_ids=[populated_run])

    assert len(built.feature_rows) == 12
    assert sorted(row["label"] for row in built.outcome_rows) == [0] * 6 + [1] * 6
    reasons = {row["exclusion_reason"] for row in built.excluded_rows}
    assert "INFRASTRUCTURE_ERROR" in reasons
    assert "SCENARIO_NOT_COMPLETED" in reasons


def test_build_refuses_when_no_scenarios_match(db_session):
    with pytest.raises(export.ExportError):
        export.build(db_session, run_ids=["RR-9999"])


def test_a_backup_used_twice_contributes_one_row(db_session, populated_run):
    make_scenario(
        db_session,
        "RS-0001-0100",
        sequence=100,
        workload_group_id="G-000",
        backup_id="BK-RSC-00",
    )

    built = export.build(db_session, run_ids=[populated_run])

    assert len(built.feature_rows) == 12
    duplicates = [
        row for row in built.excluded_rows if row["exclusion_reason"] == "DUPLICATE_BACKUP"
    ]
    assert len(duplicates) == 1


# ---------------------------------------------------------------------------
# export_dataset()
# ---------------------------------------------------------------------------


def test_export_writes_every_expected_file(db_session, populated_run, research_data_dir):
    record = export.export_dataset(
        db_session, dataset_version="v-test-1", run_ids=[populated_run]
    )
    directory = research_data_dir / "v-test-1"

    expected = {
        "features.csv",
        "features.jsonl",
        "outcomes.csv",
        "provenance.jsonl",
        "excluded_cases.csv",
        "deterministic_rules.csv",
        "train.csv",
        "validation.csv",
        "test.csv",
        "holdout.csv",
        "split_manifest.json",
        "schema.json",
        "dataset_report.json",
        "dataset_card.md",
    }
    assert expected <= {path.name for path in directory.iterdir()}
    assert record.row_count == 12
    assert record.healthy_count == 6
    assert record.failed_count == 6


def test_features_csv_holds_no_outcome_column(db_session, populated_run, research_data_dir):
    export.export_dataset(db_session, dataset_version="v-test-2", run_ids=[populated_run])

    with (research_data_dir / "v-test-2" / "features.csv").open(encoding="utf-8") as handle:
        header = next(csv.reader(handle))

    assert schema.TARGET_COLUMN not in header
    for column in schema.FORBIDDEN_FEATURE_COLUMNS - leakage.ALLOWED_TRACE_COLUMNS:
        assert column not in header
    assert header == list(schema.feature_matrix_columns())


def test_outcomes_csv_joins_to_features_on_sample_id(
    db_session, populated_run, research_data_dir
):
    export.export_dataset(db_session, dataset_version="v-test-3", run_ids=[populated_run])
    directory = research_data_dir / "v-test-3"

    with (directory / "features.csv").open(encoding="utf-8") as handle:
        feature_ids = {row["sample_id"] for row in csv.DictReader(handle)}
    with (directory / "outcomes.csv").open(encoding="utf-8") as handle:
        outcome_rows = list(csv.DictReader(handle))

    assert feature_ids == {row["sample_id"] for row in outcome_rows}
    assert {row["label"] for row in outcome_rows} == {"0", "1"}


def test_jsonl_and_csv_describe_the_same_rows(db_session, populated_run, research_data_dir):
    export.export_dataset(db_session, dataset_version="v-test-4", run_ids=[populated_run])
    directory = research_data_dir / "v-test-4"

    with (directory / "features.csv").open(encoding="utf-8") as handle:
        csv_ids = [row["sample_id"] for row in csv.DictReader(handle)]
    with (directory / "features.jsonl").open(encoding="utf-8") as handle:
        json_ids = [json.loads(line)["sample_id"] for line in handle if line.strip()]

    assert csv_ids == json_ids


def test_split_files_partition_the_dataset(db_session, populated_run, research_data_dir):
    export.export_dataset(db_session, dataset_version="v-test-5", run_ids=[populated_run])
    directory = research_data_dir / "v-test-5"

    seen: list[str] = []
    for name in ("train.csv", "validation.csv", "test.csv", "holdout.csv"):
        with (directory / name).open(encoding="utf-8") as handle:
            rows = list(csv.DictReader(handle))
        seen.extend(row["sample_id"] for row in rows)
        # The target belongs beside the features only in the split files.
        if rows:
            assert schema.TARGET_COLUMN in rows[0]

    assert len(seen) == len(set(seen)) == 12


def test_split_manifest_records_disjoint_groups(
    db_session, populated_run, research_data_dir
):
    export.export_dataset(
        db_session, dataset_version="v-test-6", run_ids=[populated_run], split_seed=11
    )

    manifest = json.loads(
        (research_data_dir / "v-test-6" / "split_manifest.json").read_text(encoding="utf-8")
    )

    assert manifest["seed"] == 11
    assert manifest["group_column"] == "workload_group_id"
    assignments = manifest["group_assignments"]
    assert len(assignments) == len(set(assignments))


def test_schema_json_documents_the_feature_contract(
    db_session, populated_run, research_data_dir
):
    export.export_dataset(db_session, dataset_version="v-test-7", run_ids=[populated_run])

    document = json.loads(
        (research_data_dir / "v-test-7" / "schema.json").read_text(encoding="utf-8")
    )

    assert document["feature_schema_version"] == schema.FEATURE_SCHEMA_VERSION
    assert document["target_column"] == schema.TARGET_COLUMN


def test_dataset_version_record_is_registered(db_session, populated_run):
    record = export.export_dataset(
        db_session, dataset_version="v-test-8", run_ids=[populated_run]
    )

    stored = db_session.get(DatasetVersion, record.dataset_id)

    assert stored is not None
    assert stored.dataset_version == "v-test-8"
    assert stored.feature_schema_version == schema.FEATURE_SCHEMA_VERSION
    assert json.loads(stored.source_research_runs) == ["RR-0001"]
    assert stored.checksum


def test_exporting_an_existing_version_requires_overwrite(db_session, populated_run):
    export.export_dataset(db_session, dataset_version="v-test-9", run_ids=[populated_run])

    with pytest.raises(export.ExportError):
        export.export_dataset(db_session, dataset_version="v-test-9", run_ids=[populated_run])

    again = export.export_dataset(
        db_session, dataset_version="v-test-9", run_ids=[populated_run], overwrite=True
    )
    assert again.row_count == 12


def test_the_same_split_seed_reproduces_the_same_assignment(
    db_session, populated_run, research_data_dir
):
    export.export_dataset(
        db_session, dataset_version="v-seed-a", run_ids=[populated_run], split_seed=123
    )
    export.export_dataset(
        db_session, dataset_version="v-seed-b", run_ids=[populated_run], split_seed=123
    )

    first = json.loads(
        (research_data_dir / "v-seed-a" / "split_manifest.json").read_text(encoding="utf-8")
    )
    second = json.loads(
        (research_data_dir / "v-seed-b" / "split_manifest.json").read_text(encoding="utf-8")
    )

    assert first["group_assignments"] == second["group_assignments"]


@pytest.mark.parametrize("version", ["../escape", "a/b", ".hidden", "", "x" * 80])
def test_a_traversal_shaped_version_is_refused(version):
    with pytest.raises(export.ExportError):
        export.resolve_export_dir(version)


def test_a_valid_version_resolves_under_the_research_root(research_data_dir):
    path = export.resolve_export_dir("v1.0_candidate-2")

    assert path.parent == research_data_dir


def test_export_refuses_when_nothing_is_labellable(db_session):
    make_application(db_session)
    make_run(db_session, "RR-0002")
    make_scenario(
        db_session,
        "RS-0002-0000",
        research_run_id="RR-0002",
        status=RESEARCH_SCENARIO_FAILED,
    )
    db_session.commit()

    with pytest.raises(export.ExportError):
        export.export_dataset(db_session, dataset_version="v-empty", run_ids=["RR-0002"])
