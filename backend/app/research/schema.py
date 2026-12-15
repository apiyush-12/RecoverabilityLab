"""Feature schema: the single declaration of what may be a model input.

Everything in this project that produces or consumes a dataset reads its
column lists from here. That is deliberate. Data leakage in a recoverability
dataset is not a subtle statistical risk -- the outcome is sitting right
there in the same database, one join away -- so the defence has to be
structural rather than a convention people remember to follow.

Three groups, and the boundaries between them are enforced by
:mod:`app.research.leakage` and asserted by the test suite:

``PREDICTOR_FEATURES``
    May be used as model input. Every one of these is knowable *before* the
    backup is restored.

``POLICY_FEATURES``
    Known before verification too, but they describe business policy rather
    than technical backup state. Kept separate because business criticality
    does not cause a backup to be unrestorable; it decides how much one
    cares. Future scheduling experiments use them; a restore-failure
    predictor should not assume them.

``OUTCOME_COLUMNS`` / ``PROVENANCE_COLUMNS``
    Targets, evaluation measurements and audit metadata. These are exported,
    because a dataset without them cannot be audited, but they are exported
    to *separate files* and never appear in the feature matrix.

Units are part of the name (``_bytes``, ``_seconds``, ``_hours``, ``_pct``)
so a future consumer cannot misread a column's scale.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

# Bump when the meaning or membership of PREDICTOR_FEATURES changes. Stored
# on every snapshot and every dataset, so an old snapshot is never silently
# reinterpreted under a new definition.
FEATURE_SCHEMA_VERSION = "1.0"

FeatureKind = Literal["numeric", "categorical", "boolean"]


@dataclass(frozen=True)
class FeatureSpec:
    name: str
    kind: FeatureKind
    description: str
    # True when a null is an expected, meaningful state rather than a defect
    # (for example: no previous backup exists, so there is no size delta).
    nullable: bool = True
    group: str = "backup"


# ---------------------------------------------------------------------------
# Predictor features: available strictly before restoration
# ---------------------------------------------------------------------------

BACKUP_FEATURES: tuple[FeatureSpec, ...] = (
    FeatureSpec("backup_size_bytes", "numeric", "Total package size recorded by the backup engine.", False),
    FeatureSpec("database_size_bytes", "numeric", "Size of the PostgreSQL archive in the package."),
    FeatureSpec("object_storage_size_bytes", "numeric", "Combined size of the captured objects."),
    FeatureSpec("backup_duration_seconds", "numeric", "Wall-clock time the capture took."),
    FeatureSpec("file_count", "numeric", "Number of objects captured.", False),
    FeatureSpec(
        "warning_count",
        "numeric",
        "Warnings the backup engine recorded during capture. Emitted by the "
        "Phase 2 engine for real conditions only; the research generator never "
        "adds warnings to mark a backup as faulty.",
        False,
    ),
    FeatureSpec(
        "backup_age_hours",
        "numeric",
        "Hours between the backup completing and this snapshot being captured.",
    ),
    FeatureSpec(
        "size_change_pct",
        "numeric",
        "Percentage change in total size against the previous completed backup. "
        "Null when no previous backup exists.",
    ),
    FeatureSpec(
        "file_count_change_pct",
        "numeric",
        "Percentage change in object count against the previous completed backup.",
    ),
    FeatureSpec(
        "backup_duration_change_pct",
        "numeric",
        "Percentage change in capture duration against the previous completed backup.",
    ),
    FeatureSpec("backup_method", "categorical", "How the archive was produced.", False),
    FeatureSpec("database_type", "categorical", "Protected database engine.", False),
    FeatureSpec("consistency_mode", "categorical", "How the capture boundary was established.", False),
)

HISTORICAL_FEATURES: tuple[FeatureSpec, ...] = (
    FeatureSpec(
        "previous_backup_count",
        "numeric",
        "Completed backups of the same application that finished strictly before "
        "this snapshot was captured.",
        False,
        group="historical",
    ),
    FeatureSpec(
        "previous_verification_count",
        "numeric",
        "Verifications of the same application that reached a verdict before this "
        "snapshot. Excludes this backup's own verification.",
        False,
        group="historical",
    ),
    FeatureSpec(
        "previous_verification_failure_rate",
        "numeric",
        "Share of those earlier verifications that FAILED. Null when there were "
        "none: a rate over zero observations is not zero, it is unknown.",
        group="historical",
    ),
    FeatureSpec(
        "hours_since_last_verification",
        "numeric",
        "Hours since the application's most recent earlier verification verdict.",
        group="historical",
    ),
    FeatureSpec(
        "previous_backup_size_bytes",
        "numeric",
        "Total size of the previous completed backup.",
        group="historical",
    ),
)

DEPENDENCY_FEATURES: tuple[FeatureSpec, ...] = (
    FeatureSpec(
        "number_of_protected_services",
        "numeric",
        "Distinct services the package depends on: the database plus object "
        "storage when objects were captured.",
        False,
        group="dependency",
    ),
    FeatureSpec(
        "expected_object_count",
        "numeric",
        "Objects the application's own records imply should exist, read from the "
        "manifest statistics rather than from the restored database.",
        group="dependency",
    ),
    FeatureSpec(
        "manifest_object_count",
        "numeric",
        "Object entries actually listed in the manifest.",
        group="dependency",
    ),
    FeatureSpec(
        "application_schema_version",
        "categorical",
        "Schema fingerprint recorded at capture time.",
        group="dependency",
    ),
    FeatureSpec(
        "schema_version_changed",
        "boolean",
        "Whether the schema fingerprint differs from the previous completed "
        "backup. Null when there is no previous backup to compare against.",
        group="dependency",
    ),
    FeatureSpec(
        "dependency_metadata_mismatch_count",
        "numeric",
        "Disagreements between independent pre-restore metadata sources, for "
        "example the manifest's object count against the backup record's.",
        False,
        group="dependency",
    ),
)

PREDICTOR_FEATURES: tuple[FeatureSpec, ...] = (
    BACKUP_FEATURES + HISTORICAL_FEATURES + DEPENDENCY_FEATURES
)

# ---------------------------------------------------------------------------
# Policy context: known before verification, but not a technical predictor
# ---------------------------------------------------------------------------

POLICY_FEATURES: tuple[FeatureSpec, ...] = (
    FeatureSpec(
        "application_criticality",
        "categorical",
        "Business criticality of the protected application. A scheduling input, "
        "not a cause of technical restore failure.",
        False,
        group="policy",
    ),
    FeatureSpec(
        "configured_rpo_minutes",
        "numeric",
        "Configured recovery point objective. A target, not a guarantee.",
        group="policy",
    ),
    FeatureSpec(
        "configured_rto_minutes",
        "numeric",
        "Configured recovery time objective. A target, not a guarantee.",
        group="policy",
    ),
)

# ---------------------------------------------------------------------------
# Deterministic rule-based findings
# ---------------------------------------------------------------------------
# Cheap pre-restore checks that *prove* a package is broken without restoring
# it. They are recorded, and they are excluded from the predictor matrix, so
# a future experiment has to show that a model beats them rather than
# quietly taking credit for rediscovering them.

DETERMINISTIC_FINDINGS: tuple[FeatureSpec, ...] = (
    FeatureSpec("rule_manifest_unreadable", "boolean", "The manifest could not be read or parsed.", False, "rule"),
    FeatureSpec("rule_manifest_invalid", "boolean", "The manifest failed structural validation.", False, "rule"),
    FeatureSpec("rule_artifact_missing", "boolean", "A manifest-listed artifact is absent from the repository.", False, "rule"),
    FeatureSpec("rule_recorded_size_mismatch", "boolean", "A stored object's size disagrees with the manifest.", False, "rule"),
    FeatureSpec("rule_any_finding", "boolean", "Any deterministic rule fired.", False, "rule"),
)

# ---------------------------------------------------------------------------
# Outcomes and provenance: never model input
# ---------------------------------------------------------------------------

TARGET_COLUMN = "label"

OUTCOME_COLUMNS: tuple[str, ...] = (
    "sample_id",
    "label",
    "restore_failed",
    "verification_status",
    "failure_category",
    "failure_is_infrastructure",
    "database_restore_duration_seconds",
    "object_restore_duration_seconds",
    "validation_duration_seconds",
    "total_verification_duration_seconds",
    "recovery_time_seconds",
    "checks_total",
    "checks_passed",
    "checks_failed",
    "checks_errored",
    "checks_skipped",
    "backup_readable",
    "restore_succeeded",
    "application_recovered",
    "outcome_timestamp",
)

PROVENANCE_COLUMNS: tuple[str, ...] = (
    "sample_id",
    "backup_id",
    "application_id",
    "verification_id",
    "scenario_id",
    "research_run_id",
    "workload_group_id",
    "workload_profile",
    "scenario_type",
    "fault_severity",
    "expected_outcome",
    "actual_outcome",
    "outcome_matched_expectation",
    "feature_schema_version",
    "feature_captured_at",
    "verification_started_at",
    "generation_seed",
)

# Columns that must never reach a feature matrix, checked by name. Anything
# matching one of these, or carrying one of the substrings below, is refused.
FORBIDDEN_FEATURE_COLUMNS: frozenset[str] = frozenset(
    set(OUTCOME_COLUMNS)
    | set(PROVENANCE_COLUMNS)
    | {spec.name for spec in DETERMINISTIC_FINDINGS}
    | {
        "injected_fault_type",
        "split",
        "train",
        "validation",
        "test",
        "holdout",
        "post_restore_checksum_failures",
        "post_restore_missing_files",
        "verification_error_message",
        "verification_duration_seconds",
    }
)

FORBIDDEN_FEATURE_SUBSTRINGS: tuple[str, ...] = (
    "scenario_type",
    "fault",
    "expected_outcome",
    "actual_outcome",
    "restore_failed",
    "verification_status",
    "failure_category",
    "post_restore",
    "checks_",
    "label",
    "split",
    "_id",
)

# Identifier-shaped columns are excluded even where they would be harmless,
# because a model that memorises identifiers scores well and learns nothing.
IDENTIFIER_COLUMNS: frozenset[str] = frozenset(
    {
        "sample_id",
        "backup_id",
        "application_id",
        "verification_id",
        "scenario_id",
        "research_run_id",
        "workload_group_id",
    }
)

# Grouping key for leakage-resistant splitting.
GROUP_COLUMN = "workload_group_id"


def predictor_names() -> list[str]:
    """Ordered predictor column names. Order is stable across exports."""
    return [spec.name for spec in PREDICTOR_FEATURES]


def policy_names() -> list[str]:
    return [spec.name for spec in POLICY_FEATURES]


def deterministic_names() -> list[str]:
    return [spec.name for spec in DETERMINISTIC_FINDINGS]


def feature_matrix_columns(*, include_policy: bool = True) -> list[str]:
    """Columns written to ``features.csv``, in deterministic order.

    ``sample_id`` leads so a row can be traced to its outcome and provenance,
    and is excluded from model input by :data:`IDENTIFIER_COLUMNS`.
    """
    columns = ["sample_id", *predictor_names()]
    if include_policy:
        columns += policy_names()
    return columns


def spec_for(name: str) -> FeatureSpec | None:
    for spec in (*PREDICTOR_FEATURES, *POLICY_FEATURES, *DETERMINISTIC_FINDINGS):
        if spec.name == name:
            return spec
    return None


def schema_document() -> dict[str, object]:
    """Machine-readable description of the schema, written to schema.json."""

    def described(specs: tuple[FeatureSpec, ...]) -> list[dict[str, object]]:
        return [
            {
                "name": spec.name,
                "kind": spec.kind,
                "nullable": spec.nullable,
                "group": spec.group,
                "description": spec.description,
            }
            for spec in specs
        ]

    return {
        "feature_schema_version": FEATURE_SCHEMA_VERSION,
        "target_column": TARGET_COLUMN,
        "target_definition": {
            "0": "Verified recoverable: a verification reached PASSED.",
            "1": "Confirmed recovery failure: a verification reached FAILED with a "
            "non-infrastructure category.",
        },
        "group_column": GROUP_COLUMN,
        "approved_predictor_columns": predictor_names(),
        "policy_columns": policy_names(),
        "deterministic_rule_columns": deterministic_names(),
        "outcome_columns": list(OUTCOME_COLUMNS),
        "provenance_columns": list(PROVENANCE_COLUMNS),
        "identifier_columns_excluded_from_input": sorted(IDENTIFIER_COLUMNS),
        "features": {
            "backup": described(BACKUP_FEATURES),
            "historical": described(HISTORICAL_FEATURES),
            "dependency": described(DEPENDENCY_FEATURES),
            "policy": described(POLICY_FEATURES),
            "deterministic_rules": described(DETERMINISTIC_FINDINGS),
        },
        "notes": [
            "Every predictor is knowable before the backup is restored.",
            "Null means unknown and is preserved as null. It is never replaced "
            "with a zero or an imputed statistic at export time.",
            "Historical features count only events that finished strictly before "
            "the snapshot's capture timestamp.",
            "Actual verification duration is an evaluation measurement and a cost "
            "signal. It is never a predictor for the backup it measures.",
            "Deterministic rule findings are recorded separately so future work "
            "must beat a rule-based baseline rather than reproduce it.",
        ],
    }
