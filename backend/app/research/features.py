"""Feature extraction: everything knowable before a backup is restored.

This module is the single implementation of the feature definitions, shared
by dataset generation now and by Phase 5 inference later. Training and
prediction computing features differently is one of the quieter ways a
pipeline goes wrong, and the only reliable fix is to have one function.

Two rules govern everything here.

**The time boundary.** Historical features count only events that finished
strictly before ``as_of``. A failure rate that includes the result being
predicted is not a feature, it is the answer. Every historical query below
carries an explicit upper bound, and the bound is recorded in the snapshot's
provenance so it can be audited rather than trusted.

**Unknown stays unknown.** A rate over zero observations is null, not zero.
A size delta with no previous backup is null, not zero. Imputation is a
modelling decision and belongs in the model, not in the dataset.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Backup, BackupPolicy, FeatureSnapshot, VerificationRun
from app.models.enums import (
    BACKUP_COMPLETED,
    INFRASTRUCTURE_FAILURE_CATEGORIES,
    VERIFICATION_FAILED,
    VERIFICATION_PASSED,
)
from app.research.schema import (
    FEATURE_SCHEMA_VERSION,
    PREDICTOR_FEATURES,
    deterministic_names,
    policy_names,
    predictor_names,
)

logger = logging.getLogger("control_plane.research.features")

SECONDS_PER_HOUR = 3600.0


class FeatureExtractionError(RuntimeError):
    """Raised when features cannot be computed for a backup."""


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


def _hours_between(later: datetime | None, earlier: datetime | None) -> float | None:
    later, earlier = _aware(later), _aware(earlier)
    if later is None or earlier is None:
        return None
    return round((later - earlier).total_seconds() / SECONDS_PER_HOUR, 6)


def _pct_change(current: float | int | None, previous: float | int | None) -> float | None:
    """Percentage change, or null where the question has no answer.

    A zero previous value makes the ratio undefined rather than infinite, so
    it returns null. Collapsing that to a large number would invent a signal.
    """
    if current is None or previous is None:
        return None
    if previous == 0:
        return None
    return round((float(current) - float(previous)) / float(previous) * 100.0, 6)


# ---------------------------------------------------------------------------
# History, bounded by as_of
# ---------------------------------------------------------------------------


def previous_completed_backup(
    session: Session, backup: Backup, as_of: datetime
) -> Backup | None:
    """The most recent completed backup of the same application before this one.

    Bounded both by ``as_of`` and by this backup's own completion time, so a
    backup taken later cannot become its predecessor.
    """
    upper = min(filter(None, [_aware(as_of), _aware(backup.completed_at) or _aware(as_of)]))
    return session.execute(
        select(Backup)
        .where(
            Backup.application_id == backup.application_id,
            Backup.backup_id != backup.backup_id,
            Backup.status == BACKUP_COMPLETED,
            Backup.completed_at.is_not(None),
            Backup.completed_at < upper,
        )
        .order_by(Backup.completed_at.desc())
        .limit(1)
    ).scalar_one_or_none()


def _earlier_verifications(
    session: Session, backup: Backup, as_of: datetime
) -> list[VerificationRun]:
    """Verdicts for the application reached strictly before ``as_of``.

    This backup's own runs are excluded outright. Even an earlier run against
    the same backup describes the thing being predicted.
    """
    return list(
        session.execute(
            select(VerificationRun)
            .where(
                VerificationRun.application_id == backup.application_id,
                VerificationRun.backup_id != backup.backup_id,
                VerificationRun.completed_at.is_not(None),
                VerificationRun.completed_at < _aware(as_of),
                VerificationRun.status.in_((VERIFICATION_PASSED, VERIFICATION_FAILED)),
            )
            .order_by(VerificationRun.completed_at.desc())
        ).scalars()
    )


def historical_features(
    session: Session, backup: Backup, as_of: datetime
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Historical features plus the provenance describing their bounds."""
    previous = previous_completed_backup(session, backup, as_of)
    earlier = _earlier_verifications(session, backup, as_of)

    completed_before = session.execute(
        select(func.count())
        .select_from(Backup)
        .where(
            Backup.application_id == backup.application_id,
            Backup.backup_id != backup.backup_id,
            Backup.status == BACKUP_COMPLETED,
            Backup.completed_at.is_not(None),
            Backup.completed_at < _aware(as_of),
        )
    ).scalar_one()

    failures = sum(1 for run in earlier if run.status == VERIFICATION_FAILED)
    features = {
        "previous_backup_count": int(completed_before),
        "previous_verification_count": len(earlier),
        # Null, not zero: no observations means the rate is unknown.
        "previous_verification_failure_rate": (
            round(failures / len(earlier), 6) if earlier else None
        ),
        "hours_since_last_verification": (
            _hours_between(as_of, earlier[0].completed_at) if earlier else None
        ),
        "previous_backup_size_bytes": previous.total_size_bytes if previous else None,
    }
    provenance = {
        "as_of": _aware(as_of).isoformat(),
        "history_upper_bound_exclusive": _aware(as_of).isoformat(),
        "previous_backup_id": previous.backup_id if previous else None,
        "earlier_verification_count": len(earlier),
        "earlier_verification_failures": failures,
        "earlier_verification_ids": [run.verification_id for run in earlier[:50]],
        "own_backup_verifications_excluded": True,
    }
    return features, provenance


# ---------------------------------------------------------------------------
# Backup, dependency and policy features
# ---------------------------------------------------------------------------


def backup_features(
    session: Session, backup: Backup, as_of: datetime, previous: Backup | None
) -> dict[str, Any]:
    return {
        "backup_size_bytes": backup.total_size_bytes,
        "database_size_bytes": backup.database_size_bytes,
        "object_storage_size_bytes": backup.object_storage_size_bytes,
        "backup_duration_seconds": backup.duration_seconds,
        "file_count": backup.file_count,
        "warning_count": backup.warning_count,
        "backup_age_hours": _hours_between(as_of, backup.completed_at),
        "size_change_pct": _pct_change(
            backup.total_size_bytes, previous.total_size_bytes if previous else None
        ),
        "file_count_change_pct": _pct_change(
            backup.file_count, previous.file_count if previous else None
        ),
        "backup_duration_change_pct": _pct_change(
            backup.duration_seconds, previous.duration_seconds if previous else None
        ),
        "backup_method": backup.backup_method,
        "database_type": backup.database_type,
        "consistency_mode": backup.consistency_mode,
    }


def dependency_features(
    backup: Backup, manifest: dict[str, Any] | None, previous: Backup | None
) -> dict[str, Any]:
    """Indicators derived only from pre-restore metadata.

    ``manifest`` is the package's own manifest, read from the repository.
    When it is unavailable the counts are null rather than guessed, and the
    mismatch counter does not fire: an unreadable manifest is recorded as a
    deterministic rule finding, not smuggled in as a feature.
    """
    statistics = (manifest or {}).get("statistics") or {}
    manifest_objects = manifest.get("objects") if isinstance(manifest, dict) else None
    manifest_object_count = len(manifest_objects) if isinstance(manifest_objects, list) else None
    expected_object_count = statistics.get("file_count")
    if not isinstance(expected_object_count, int):
        expected_object_count = None

    mismatches = 0
    if manifest_object_count is not None and expected_object_count is not None:
        mismatches += int(manifest_object_count != expected_object_count)
    if manifest_object_count is not None:
        mismatches += int(manifest_object_count != backup.file_count)
    manifest_db_size = (manifest or {}).get("database", {}).get("size_bytes")
    if isinstance(manifest_db_size, int) and backup.database_size_bytes is not None:
        mismatches += int(manifest_db_size != backup.database_size_bytes)

    schema_version = backup.application_schema_version
    previous_schema = previous.application_schema_version if previous else None
    schema_changed: bool | None
    if previous is None or previous_schema is None or schema_version is None:
        schema_changed = None
    else:
        schema_changed = schema_version != previous_schema

    # The database always counts; object storage counts only when the package
    # actually contains objects.
    services = 1 + int((backup.file_count or 0) > 0)

    return {
        "number_of_protected_services": services,
        "expected_object_count": expected_object_count,
        "manifest_object_count": manifest_object_count,
        "application_schema_version": schema_version,
        "schema_version_changed": schema_changed,
        "dependency_metadata_mismatch_count": mismatches,
    }


def policy_features(session: Session, backup: Backup) -> dict[str, Any]:
    policy = session.execute(
        select(BackupPolicy).where(BackupPolicy.application_id == backup.application_id)
    ).scalar_one_or_none()
    return {
        "application_criticality": backup.application_criticality,
        "configured_rpo_minutes": policy.rpo_minutes if policy else None,
        "configured_rto_minutes": policy.rto_minutes if policy else None,
    }


# ---------------------------------------------------------------------------
# Deterministic rule findings
# ---------------------------------------------------------------------------


def deterministic_findings(
    *,
    manifest: dict[str, Any] | None,
    manifest_error: str | None = None,
    manifest_valid: bool | None = None,
    missing_artifacts: list[str] | None = None,
    size_mismatches: list[str] | None = None,
) -> dict[str, Any]:
    """Cheap pre-restore proofs that a package is broken.

    These are recorded, never offered as model input. A dataset in which a
    model's apparent skill came from rediscovering "the manifest lists a file
    that is not there" would be measuring the wrong thing.
    """
    unreadable = manifest is None or bool(manifest_error)
    invalid = bool(manifest_valid is False)
    missing = bool(missing_artifacts)
    size_bad = bool(size_mismatches)
    findings = {
        "rule_manifest_unreadable": unreadable,
        "rule_manifest_invalid": invalid,
        "rule_artifact_missing": missing,
        "rule_recorded_size_mismatch": size_bad,
    }
    findings["rule_any_finding"] = any(findings.values())
    findings["detail"] = {
        "manifest_error": manifest_error,
        "missing_artifacts": (missing_artifacts or [])[:50],
        "size_mismatches": (size_mismatches or [])[:50],
    }
    return findings


# ---------------------------------------------------------------------------
# The public entry point
# ---------------------------------------------------------------------------


def extract_features(
    session: Session,
    backup: Backup,
    *,
    as_of: datetime | None = None,
    manifest: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute every predictor and policy feature for one backup.

    ``as_of`` is the prediction timestamp. It defaults to now, and in the
    generation pipeline it is the moment just before the verification is
    requested.
    """
    as_of = _aware(as_of) or datetime.now(timezone.utc)
    previous = previous_completed_backup(session, backup, as_of)
    history, provenance = historical_features(session, backup, as_of)

    features: dict[str, Any] = {}
    features.update(backup_features(session, backup, as_of, previous))
    features.update(history)
    features.update(dependency_features(backup, manifest, previous))
    features.update(policy_features(session, backup))

    expected = set(predictor_names()) | set(policy_names())
    produced = set(features)
    if produced != expected:
        # A feature silently appearing or vanishing would corrupt the dataset
        # without any error, so this disagreement is fatal rather than logged.
        raise FeatureExtractionError(
            "extracted features do not match the declared schema: "
            f"missing={sorted(expected - produced)} unexpected={sorted(produced - expected)}"
        )

    features["_provenance"] = provenance
    return features


def capture_snapshot(
    session: Session,
    backup: Backup,
    *,
    verification_id: str | None,
    scenario_id: str | None = None,
    as_of: datetime | None = None,
    manifest: dict[str, Any] | None = None,
    findings: dict[str, Any] | None = None,
) -> FeatureSnapshot:
    """Freeze the pre-verification features for one backup.

    Must be called *before* the verification starts. The ordering is checked
    again at labelling time against the run's ``started_at``, so a snapshot
    taken too late is excluded from the dataset rather than quietly used.
    """
    as_of = _aware(as_of) or datetime.now(timezone.utc)
    features = extract_features(session, backup, as_of=as_of, manifest=manifest)
    provenance = features.pop("_provenance")

    snapshot = FeatureSnapshot(
        backup_id=backup.backup_id,
        scenario_id=scenario_id,
        verification_id=verification_id,
        feature_schema_version=FEATURE_SCHEMA_VERSION,
        captured_at=as_of,
        features=json.dumps(features, sort_keys=True, default=str),
        provenance=json.dumps(provenance, sort_keys=True, default=str),
        deterministic_findings=json.dumps(findings or {}, sort_keys=True, default=str),
    )
    session.add(snapshot)
    session.commit()
    session.refresh(snapshot)
    logger.info(
        "Feature snapshot captured",
        extra={
            "context": {
                "backup_id": backup.backup_id,
                "verification_id": verification_id,
                "feature_schema_version": FEATURE_SCHEMA_VERSION,
                "captured_at": as_of.isoformat(),
            }
        },
    )
    return snapshot


def load_snapshot_features(snapshot: FeatureSnapshot) -> dict[str, Any]:
    try:
        return json.loads(snapshot.features)
    except (TypeError, ValueError) as exc:
        raise FeatureExtractionError(
            f"feature snapshot {snapshot.id} does not contain valid JSON"
        ) from exc


def load_snapshot_findings(snapshot: FeatureSnapshot) -> dict[str, Any]:
    if not snapshot.deterministic_findings:
        return {}
    try:
        return json.loads(snapshot.deterministic_findings)
    except (TypeError, ValueError):
        return {}


def missing_value_summary(rows: list[dict[str, Any]]) -> dict[str, int]:
    """Count nulls per declared feature across a set of extracted rows."""
    names = [spec.name for spec in PREDICTOR_FEATURES] + policy_names()
    return {name: sum(1 for row in rows if row.get(name) is None) for name in names}


def infrastructure_categories() -> tuple[str, ...]:
    return INFRASTRUCTURE_FAILURE_CATEGORIES


__all__ = [
    "FeatureExtractionError",
    "backup_features",
    "capture_snapshot",
    "dependency_features",
    "deterministic_findings",
    "deterministic_names",
    "extract_features",
    "historical_features",
    "load_snapshot_features",
    "load_snapshot_findings",
    "missing_value_summary",
    "policy_features",
    "previous_completed_backup",
]
