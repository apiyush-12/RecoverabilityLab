"""Versioned dataset export.

Four files carry the data and they are deliberately kept apart:

``features.csv`` / ``features.jsonl``
    Approved predictor columns only, plus ``sample_id`` so a row can be
    traced. Written after :mod:`app.research.leakage` has passed.

``outcomes.csv``
    Targets and measured verification cost, keyed by ``sample_id``.

``provenance.jsonl``
    Scenario type, injected fault severity, expectation, seeds, identifiers.
    Everything needed to audit the dataset and nothing that may be fed to a
    model.

``excluded_cases.csv``
    Every candidate that produced no row, with the reason. A dataset that
    silently drops its infrastructure errors looks better than it is.

Splitting these into separate files is doing real work. A single wide CSV
with an ``ignore these columns`` note in the README is one careless
``read_csv`` away from training on the answer.
"""
from __future__ import annotations

import csv
import hashlib
import json
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import Backup, DatasetVersion, ResearchRun, ResearchScenario
from app.models.enums import (
    EXCLUDE_DUPLICATE_BACKUP,
    EXCLUDE_SCENARIO_NOT_COMPLETED,
    RESEARCH_SCENARIO_COMPLETED,
    SPLIT_HOLDOUT,
    SPLIT_TEST,
    SPLIT_TRAIN,
    SPLIT_VALIDATION,
)
from app.research import labeling, leakage, quality, splitting
from app.research.features import load_snapshot_features, load_snapshot_findings
from app.research.schema import (
    FEATURE_SCHEMA_VERSION,
    OUTCOME_COLUMNS,
    TARGET_COLUMN,
    deterministic_names,
    feature_matrix_columns,
    schema_document,
)

logger = logging.getLogger("control_plane.research.export")

DATASET_NAME = "recoverability_restore_failure"
VERSION_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,39}$")

EXCLUDED_COLUMNS = (
    "sample_id",
    "scenario_id",
    "backup_id",
    "research_run_id",
    "workload_group_id",
    "scenario_type",
    "expected_outcome",
    "actual_outcome",
    "exclusion_reason",
    "detail",
)


class ExportError(RuntimeError):
    """Raised when a dataset cannot be exported."""


@dataclass
class DatasetBuild:
    feature_rows: list[dict[str, Any]]
    outcome_rows: list[dict[str, Any]]
    provenance_rows: list[dict[str, Any]]
    excluded_rows: list[dict[str, Any]]
    rule_rows: list[dict[str, Any]]
    source_run_ids: list[str]
    scenario_total: int


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


def dataset_root() -> Path:
    return Path(get_settings().research_data_dir) / "datasets"


def resolve_export_dir(dataset_version: str) -> Path:
    """Directory for one dataset version, confined to the research root.

    The version string is pattern-checked rather than sanitised, so a
    traversal attempt is refused outright instead of quietly rewritten.
    """
    if not VERSION_PATTERN.match(dataset_version):
        # The pattern admits no separator, no leading dot and no "..", so a
        # traversal attempt is refused outright rather than sanitised into
        # something that looks acceptable.
        raise ExportError(
            f"dataset version {dataset_version!r} must match {VERSION_PATTERN.pattern}"
        )
    return dataset_root() / dataset_version


# ---------------------------------------------------------------------------
# Building the rows
# ---------------------------------------------------------------------------


def _scenarios_for(session: Session, run_ids: Sequence[str] | None) -> list[ResearchScenario]:
    statement = select(ResearchScenario).order_by(
        ResearchScenario.research_run_id, ResearchScenario.sequence
    )
    if run_ids:
        statement = statement.where(ResearchScenario.research_run_id.in_(list(run_ids)))
    return list(session.execute(statement).scalars())


def build(session: Session, *, run_ids: Sequence[str] | None = None) -> DatasetBuild:
    """Apply the labelling rules across every scenario and assemble the rows."""
    scenarios = _scenarios_for(session, run_ids)
    if not scenarios:
        raise ExportError(
            "no research scenarios match this request; generate a research run "
            "before exporting a dataset"
        )

    feature_rows: list[dict[str, Any]] = []
    outcome_rows: list[dict[str, Any]] = []
    provenance_rows: list[dict[str, Any]] = []
    excluded_rows: list[dict[str, Any]] = []
    rule_rows: list[dict[str, Any]] = []
    seen_backups: dict[str, str] = {}
    source_runs: list[str] = []

    for scenario in scenarios:
        if scenario.research_run_id not in source_runs:
            source_runs.append(scenario.research_run_id)
        sample_id = scenario.scenario_id

        def exclude(reason: str, detail: str) -> None:
            excluded_rows.append(
                {
                    "sample_id": sample_id,
                    "scenario_id": scenario.scenario_id,
                    "backup_id": scenario.backup_id,
                    "research_run_id": scenario.research_run_id,
                    "workload_group_id": scenario.workload_group_id,
                    "scenario_type": scenario.scenario_type,
                    "expected_outcome": scenario.expected_outcome,
                    "actual_outcome": scenario.actual_outcome,
                    "exclusion_reason": reason,
                    "detail": detail,
                }
            )

        if scenario.status != RESEARCH_SCENARIO_COMPLETED or not scenario.backup_id:
            exclude(
                scenario.exclusion_reason or EXCLUDE_SCENARIO_NOT_COMPLETED,
                f"scenario status {scenario.status}"
                + (f": {scenario.error_message}" if scenario.error_message else ""),
            )
            continue

        if scenario.backup_id in seen_backups:
            # One backup contributes one row. A backup that was verified by
            # several scenarios would otherwise be counted repeatedly and
            # would dominate whichever split it landed in.
            exclude(
                EXCLUDE_DUPLICATE_BACKUP,
                f"backup already represented by sample {seen_backups[scenario.backup_id]}",
            )
            continue

        backup = session.get(Backup, scenario.backup_id)
        if backup is None:
            exclude("BACKUP_MISSING", f"backup {scenario.backup_id} no longer exists")
            continue

        decision = labeling.decide(session, backup)
        if not decision.included or decision.verification is None:
            exclude(decision.exclusion_reason or "UNKNOWN", decision.detail or "")
            continue

        snapshot = labeling.snapshot_for(
            session, backup.backup_id, decision.verification.verification_id
        )
        if snapshot is None:  # pragma: no cover - decide() already enforces this
            exclude("NO_FEATURE_SNAPSHOT", "no pre-verification snapshot")
            continue

        features = load_snapshot_features(snapshot)
        seen_backups[scenario.backup_id] = sample_id

        feature_rows.append({"sample_id": sample_id, **features})
        outcome_rows.append(
            {
                "sample_id": sample_id,
                **labeling.outcome_record(decision.verification, decision.label),
            }
        )
        provenance_rows.append(
            {
                "sample_id": sample_id,
                "backup_id": backup.backup_id,
                "application_id": backup.application_id,
                "verification_id": decision.verification.verification_id,
                "scenario_id": scenario.scenario_id,
                "research_run_id": scenario.research_run_id,
                "workload_group_id": scenario.workload_group_id,
                "workload_profile": scenario.workload_profile,
                "scenario_type": scenario.scenario_type,
                "fault_severity": scenario.fault_severity,
                "expected_outcome": scenario.expected_outcome,
                "actual_outcome": scenario.actual_outcome,
                "outcome_matched_expectation": scenario.outcome_matched_expectation,
                "feature_schema_version": snapshot.feature_schema_version,
                "feature_captured_at": _aware(snapshot.captured_at).isoformat(),
                "verification_started_at": (
                    _aware(decision.verification.started_at).isoformat()
                    if decision.verification.started_at
                    else None
                ),
                "generation_seed": scenario.generation_seed,
                "conflicting_outcomes": labeling.conflicts_document(decision),
            }
        )
        findings = load_snapshot_findings(snapshot)
        rule_rows.append(
            {
                "sample_id": sample_id,
                **{name: bool(findings.get(name)) for name in deterministic_names()},
            }
        )

    return DatasetBuild(
        feature_rows=feature_rows,
        outcome_rows=outcome_rows,
        provenance_rows=provenance_rows,
        excluded_rows=excluded_rows,
        rule_rows=rule_rows,
        source_run_ids=source_runs,
        scenario_total=len(scenarios),
    )


# ---------------------------------------------------------------------------
# Writing the files
# ---------------------------------------------------------------------------


def _write_csv(path: Path, columns: Sequence[str], rows: Iterable[dict[str, Any]]) -> int:
    """Write a CSV with a fixed column order and UTF-8 encoding.

    ``newline=""`` matters on Windows: without it every row gains a stray
    carriage return and checksums stop matching across platforms.
    """
    count = 0
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(columns), extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({column: _csv_value(row.get(column)) for column in columns})
            count += 1
    return count


def _csv_value(value: Any) -> Any:
    """Render a value for CSV, keeping null distinct from empty string."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    return value


def _write_jsonl(path: Path, rows: Iterable[dict[str, Any]]) -> int:
    count = 0
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        for row in rows:
            handle.write(json.dumps(row, sort_keys=True, default=str) + "\n")
            count += 1
    return count


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.write_text(
        json.dumps(payload, indent=2, sort_keys=True, default=str) + "\n", encoding="utf-8"
    )


def _sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


# ---------------------------------------------------------------------------
# The export entry point
# ---------------------------------------------------------------------------


def export_dataset(
    session: Session,
    *,
    dataset_version: str,
    run_ids: Sequence[str] | None = None,
    split_seed: int = 42,
    holdout_scenario_types: Sequence[str] = (),
    holdout_workload_profiles: Sequence[str] = (),
    overwrite: bool = False,
) -> DatasetVersion:
    """Build, validate, split and write a complete dataset version."""
    settings = get_settings()
    directory = resolve_export_dir(dataset_version)
    if directory.exists() and any(directory.iterdir()) and not overwrite:
        raise ExportError(
            f"dataset version '{dataset_version}' already exists at {directory}; "
            "choose a new version rather than overwriting published data"
        )
    directory.mkdir(parents=True, exist_ok=True)

    built = build(session, run_ids=run_ids)
    if not built.feature_rows:
        raise ExportError(
            "no scenario produced a usable training row. "
            f"{len(built.excluded_rows)} candidate(s) were excluded; see "
            "excluded_cases.csv once a run has completed."
        )

    feature_columns = feature_matrix_columns()
    labels = [int(row["label"]) for row in built.outcome_rows]

    # Structural gate. Raises rather than warns.
    leak_report = leakage.assert_no_leakage(
        columns=feature_columns, rows=built.feature_rows, labels=labels
    )

    split_rows = [
        {
            "sample_id": provenance["sample_id"],
            "label": outcome["label"],
            "workload_group_id": provenance["workload_group_id"],
            "scenario_type": provenance["scenario_type"],
            "workload_profile": provenance["workload_profile"],
        }
        for provenance, outcome in zip(built.provenance_rows, built.outcome_rows)
    ]
    split = splitting.split_dataset(
        split_rows,
        seed=split_seed,
        holdout_scenario_types=holdout_scenario_types,
        holdout_workload_profiles=holdout_workload_profiles,
    )

    # Re-check with the splits in hand: group overlap is only visible now.
    leak_report = leakage.assert_no_leakage(
        columns=feature_columns,
        rows=built.feature_rows,
        labels=labels,
        splits=splitting.groups_by_split(split),
    )

    # --- write -------------------------------------------------------------
    features_path = directory / "features.csv"
    _write_csv(features_path, feature_columns, built.feature_rows)
    _write_jsonl(
        directory / "features.jsonl",
        [{column: row.get(column) for column in feature_columns} for row in built.feature_rows],
    )
    _write_csv(directory / "outcomes.csv", OUTCOME_COLUMNS, built.outcome_rows)
    _write_jsonl(directory / "provenance.jsonl", built.provenance_rows)
    _write_csv(directory / "excluded_cases.csv", EXCLUDED_COLUMNS, built.excluded_rows)
    _write_csv(
        directory / "deterministic_rules.csv",
        ["sample_id", *deterministic_names()],
        built.rule_rows,
    )

    features_by_sample = {row["sample_id"]: row for row in built.feature_rows}
    labels_by_sample = {row["sample_id"]: row["label"] for row in built.outcome_rows}
    split_counts: dict[str, int] = {}
    for name, filename in (
        (SPLIT_TRAIN, "train.csv"),
        (SPLIT_VALIDATION, "validation.csv"),
        (SPLIT_TEST, "test.csv"),
        (SPLIT_HOLDOUT, "holdout.csv"),
    ):
        members = [
            {**features_by_sample[sample_id], TARGET_COLUMN: labels_by_sample[sample_id]}
            for sample_id, assigned in split.assignments.items()
            if assigned == name
        ]
        members.sort(key=lambda row: str(row["sample_id"]))
        # Training exports carry the target column, which is the one place it
        # legitimately sits beside the features. Everything else is identical
        # to features.csv, so a consumer cannot pick up an extra column.
        split_counts[name] = _write_csv(
            directory / filename, [*feature_columns, TARGET_COLUMN], members
        )

    split_manifest = split.manifest(dataset_version)
    _write_json(directory / "split_manifest.json", split_manifest)
    _write_json(directory / "schema.json", schema_document())

    report = quality.analyse(
        feature_rows=built.feature_rows,
        outcome_rows=built.outcome_rows,
        provenance_rows=built.provenance_rows,
        excluded_rows=built.excluded_rows,
        generated_at=_utcnow().isoformat(),
        split_manifest=split_manifest,
        leakage=leak_report.as_dict(),
        generation_duration_seconds=_generation_duration(session, built.source_run_ids),
        scenario_counts={"total": built.scenario_total},
    )
    _write_json(directory / "dataset_report.json", report.as_dict())

    checksum = _sha256_of(features_path)
    (directory / "dataset_card.md").write_text(
        _dataset_card(
            dataset_version=dataset_version,
            build=built,
            report=report,
            split_manifest=split_manifest,
            checksum=checksum,
        ),
        encoding="utf-8",
    )

    counts = {
        "healthy": report.class_distribution["healthy_label_0"],
        "failed": report.class_distribution["failed_label_1"],
    }
    record = _register(
        session,
        dataset_version=dataset_version,
        directory=directory,
        built=built,
        report=report,
        split=split,
        split_counts=split_counts,
        counts=counts,
        checksum=checksum,
        settings_root=settings.research_data_dir,
    )
    logger.info(
        "Dataset exported",
        extra={
            "context": {
                "dataset_version": dataset_version,
                "rows": len(built.feature_rows),
                "excluded": len(built.excluded_rows),
                "quality_status": report.status,
            }
        },
    )
    return record


def _generation_duration(session: Session, run_ids: Sequence[str]) -> float | None:
    total = 0.0
    found = False
    for run_id in run_ids:
        run = session.get(ResearchRun, run_id)
        if run is not None and run.duration_seconds is not None:
            total += run.duration_seconds
            found = True
    return round(total, 3) if found else None


def _register(
    session: Session,
    *,
    dataset_version: str,
    directory: Path,
    built: DatasetBuild,
    report: quality.QualityReport,
    split: splitting.SplitResult,
    split_counts: dict[str, int],
    counts: dict[str, int],
    checksum: str,
    settings_root: str,
) -> DatasetVersion:
    dataset_id = f"DS-{dataset_version}"
    existing = session.get(DatasetVersion, dataset_id)
    record = existing or DatasetVersion(
        dataset_id=dataset_id,
        dataset_name=DATASET_NAME,
        dataset_version=dataset_version,
    )
    record.feature_schema_version = FEATURE_SCHEMA_VERSION
    record.source_research_runs = json.dumps(built.source_run_ids)
    record.row_count = len(built.feature_rows)
    record.excluded_row_count = len(built.excluded_rows)
    record.healthy_count = counts["healthy"]
    record.failed_count = counts["failed"]
    record.feature_count = len(feature_matrix_columns()) - 1
    record.group_count = report.totals["independent_workload_groups"]
    try:
        record.export_location = str(directory.relative_to(Path(settings_root)))
    except ValueError:  # pragma: no cover - directory is always under the root
        record.export_location = directory.name
    record.checksum = checksum
    record.split_seed = split.seed
    record.train_count = split_counts.get(SPLIT_TRAIN, 0)
    record.validation_count = split_counts.get(SPLIT_VALIDATION, 0)
    record.test_count = split_counts.get(SPLIT_TEST, 0)
    record.holdout_count = split_counts.get(SPLIT_HOLDOUT, 0)
    record.quality_report = json.dumps(report.as_dict(), default=str)
    record.quality_status = report.status
    if existing is None:
        session.add(record)
    session.commit()
    session.refresh(record)
    return record


def _dataset_card(
    *,
    dataset_version: str,
    build: DatasetBuild,
    report: quality.QualityReport,
    split_manifest: dict[str, Any],
    checksum: str,
) -> str:
    """A dataset card describing origin, composition, use and limitations."""
    warnings = report.warnings or ["None recorded."]
    lines = [
        f"# Dataset card: {DATASET_NAME} {dataset_version}",
        "",
        "## Origin",
        "",
        "Every row in this dataset comes from a backup that was actually created by",
        "the RecoverabilityLab Phase 2 backup engine and actually restored by the",
        "Phase 3 verification worker into an isolated recovery environment. No label",
        "is asserted by the fault injector; each one is read back from verification",
        "evidence.",
        "",
        f"- Feature schema version: `{report.feature_schema_version}`",
        f"- Source research runs: {', '.join(build.source_run_ids) or 'none'}",
        f"- Scenarios considered: {build.scenario_total}",
        f"- features.csv SHA-256: `{checksum}`",
        "",
        "## Composition",
        "",
        f"- Usable samples: {len(build.feature_rows)}",
        f"- Verified recoverable (label 0): {report.class_distribution['healthy_label_0']}",
        f"- Confirmed recovery failure (label 1): {report.class_distribution['failed_label_1']}",
        f"- Excluded candidates: {len(build.excluded_rows)}",
        f"- Independent workload groups: {report.totals['independent_workload_groups']}",
        f"- Predictor features: {report.totals['feature_count']}",
        "",
        "### Scenario types",
        "",
    ]
    for name, count in sorted(report.scenario_types.items()):
        lines.append(f"- {name}: {count}")
    lines += [
        "",
        "### Splits",
        "",
        f"Grouped by workload lineage, seed {split_manifest.get('seed')}. No workload",
        "group appears in more than one split.",
        "",
    ]
    for name, count in sorted(split_manifest.get("realised_counts", {}).items()):
        lines.append(f"- {name}: {count}")
    lines += [
        "",
        "## Intended use",
        "",
        "Research on restore-failure prediction and verification scheduling under a",
        "limited verification budget. Specifically not intended for operational",
        "decisions about whether a real backup can be skipped: the workloads are",
        "synthetic, the fault distribution was chosen by the generator rather than",
        "observed in the wild, and the scale is small.",
        "",
        "## Limitations",
        "",
        "- Faults were injected deliberately, so their prevalence reflects the",
        "  scenario configuration, not any real-world base rate.",
        "- Some failure modes are not observable from pre-restore metadata at all.",
        "  Corruption inside an archive whose recorded size and checksum are",
        "  unchanged in the metadata, for example, leaves no pre-test trace. That",
        "  ceiling is a finding about recoverability, not a defect to engineer away.",
        "- Deterministic rules already detect several failure classes without any",
        "  model. They are exported separately in `deterministic_rules.csv` so a",
        "  model has to beat them rather than rediscover them.",
        "- Verification duration is an observed cost and an evaluation target. It is",
        "  not available as a predictor for the backup it measures.",
        "",
        "## Quality warnings",
        "",
    ]
    lines += [f"- {warning}" for warning in warnings]
    lines += [
        "",
        f"Overall quality status: **{report.status}**",
        "",
        "See `dataset_report.json` for the full analysis, `schema.json` for the",
        "column definitions and `excluded_cases.csv` for every candidate that",
        "produced no row.",
        "",
    ]
    return "\n".join(lines)


__all__ = [
    "DATASET_NAME",
    "DatasetBuild",
    "ExportError",
    "build",
    "dataset_root",
    "export_dataset",
    "resolve_export_dir",
]
