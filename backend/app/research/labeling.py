"""Ground-truth labelling from real verification evidence.

A label here is never asserted by the thing that injected the fault. It is
read back out of a Phase 3 verification that actually ran, which means the
dataset can disagree with the experiment -- and when it does, that
disagreement is recorded rather than resolved in favour of the expectation.

The mapping is deliberately narrow:

====================================  =========
Verification outcome                  Label
====================================  =========
PASSED                                0
FAILED, non-infrastructure category   1
ERROR                                 excluded
INTERRUPTED                           excluded
QUEUED / RUNNING                      excluded
anything else                         excluded
====================================  =========

The ERROR exclusion is the one that matters most. An ERROR means the
verification lab broke, not that the backup is bad. Training a model to
predict "this backup will fail" on rows where the only thing that failed was
a container would teach it to predict infrastructure outages, and the
resulting accuracy would look fine.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Backup, FeatureSnapshot, ResearchScenario, VerificationRun
from app.models.enums import (
    EXCLUDE_AMBIGUOUS_OUTCOME,
    EXCLUDE_INFRASTRUCTURE_ERROR,
    EXCLUDE_INTERRUPTED,
    EXCLUDE_NO_FEATURE_SNAPSHOT,
    EXCLUDE_NO_VERIFICATION,
    EXCLUDE_SNAPSHOT_AFTER_VERIFICATION,
    EXCLUDE_VERIFICATION_INCOMPLETE,
    INFRASTRUCTURE_FAILURE_CATEGORIES,
    LABEL_RECOVERABLE,
    LABEL_UNRECOVERABLE,
    VERIFICATION_ERROR,
    VERIFICATION_FAILED,
    VERIFICATION_INTERRUPTED,
    VERIFICATION_PASSED,
)

# Policy for a backup verified more than once: use the most recent run that
# reached a usable verdict. Stated explicitly here and written into the
# dataset card, because "the latest result" is ambiguous when some of the
# later results are infrastructure errors.
LATEST_ELIGIBLE_POLICY = (
    "latest_eligible: the most recently completed PASSED or FAILED run, ignoring "
    "ERROR and INTERRUPTED runs, which are recorded as conflicts but never "
    "become the row's label"
)


@dataclass
class LabelDecision:
    """The outcome of applying the labelling rules to one backup."""

    backup_id: str
    included: bool
    label: int | None = None
    verification: VerificationRun | None = None
    exclusion_reason: str | None = None
    detail: str | None = None
    # Earlier or later runs for the same backup that reached a *different*
    # verdict. Recorded for investigation; never averaged away.
    conflicting_runs: list[dict[str, Any]] = field(default_factory=list)
    # Runs discarded as infrastructure noise while choosing the verdict.
    ignored_runs: list[dict[str, Any]] = field(default_factory=list)


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


def is_infrastructure_failure(category: str | None) -> bool:
    return category in INFRASTRUCTURE_FAILURE_CATEGORIES


def label_for_run(run: VerificationRun) -> int | None:
    """The binary label for one run, or None when it must be excluded."""
    if run.status == VERIFICATION_PASSED:
        return LABEL_RECOVERABLE
    if run.status == VERIFICATION_FAILED and not is_infrastructure_failure(run.failure_category):
        return LABEL_UNRECOVERABLE
    return None


def exclusion_for_run(run: VerificationRun | None) -> str | None:
    """Why a run cannot produce a label."""
    if run is None:
        return EXCLUDE_NO_VERIFICATION
    if run.status == VERIFICATION_ERROR:
        return EXCLUDE_INFRASTRUCTURE_ERROR
    if run.status == VERIFICATION_INTERRUPTED:
        return EXCLUDE_INTERRUPTED
    if run.status in (VERIFICATION_PASSED, VERIFICATION_FAILED):
        if is_infrastructure_failure(run.failure_category):
            # A FAILED verdict carrying an infrastructure category is
            # self-contradictory. Rather than pick a reading, exclude it.
            return EXCLUDE_INFRASTRUCTURE_ERROR
        return None
    return EXCLUDE_VERIFICATION_INCOMPLETE


def _summarise(run: VerificationRun) -> dict[str, Any]:
    return {
        "verification_id": run.verification_id,
        "status": run.status,
        "failure_category": run.failure_category,
        "completed_at": _aware(run.completed_at).isoformat() if run.completed_at else None,
    }


def runs_for_backup(session: Session, backup_id: str) -> list[VerificationRun]:
    """Every run against a backup, newest finished first."""
    return list(
        session.execute(
            select(VerificationRun)
            .where(VerificationRun.backup_id == backup_id)
            .order_by(VerificationRun.queued_at.desc(), VerificationRun.verification_id.desc())
        ).scalars()
    )


def choose_verification(runs: list[VerificationRun]) -> tuple[VerificationRun | None, list, list]:
    """Pick the run that supplies the label under the documented policy.

    Returns ``(chosen, conflicting, ignored)``. A backup verified repeatedly
    yields exactly one row, so a heavily retested backup cannot dominate the
    training set.
    """
    usable = [run for run in runs if exclusion_for_run(run) is None]
    ignored = [_summarise(run) for run in runs if exclusion_for_run(run) is not None]
    if not usable:
        return None, [], ignored

    usable.sort(
        key=lambda run: (_aware(run.completed_at) or datetime.min.replace(tzinfo=timezone.utc)),
        reverse=True,
    )
    chosen = usable[0]
    chosen_label = label_for_run(chosen)
    conflicting = [
        _summarise(run) for run in usable[1:] if label_for_run(run) != chosen_label
    ]
    return chosen, conflicting, ignored


def snapshot_for(
    session: Session, backup_id: str, verification_id: str | None
) -> FeatureSnapshot | None:
    """The snapshot captured for a particular verification, if one exists.

    Falls back to the latest snapshot for the backup that was captured before
    that verification started, which covers a snapshot taken before the
    verification id was known.
    """
    if verification_id:
        exact = session.execute(
            select(FeatureSnapshot).where(
                FeatureSnapshot.backup_id == backup_id,
                FeatureSnapshot.verification_id == verification_id,
            )
        ).scalar_one_or_none()
        if exact is not None:
            return exact
    return session.execute(
        select(FeatureSnapshot)
        .where(
            FeatureSnapshot.backup_id == backup_id,
            FeatureSnapshot.verification_id.is_(None),
        )
        .order_by(FeatureSnapshot.captured_at.desc())
        .limit(1)
    ).scalar_one_or_none()


def decide(
    session: Session,
    backup: Backup,
    *,
    require_snapshot: bool = True,
) -> LabelDecision:
    """Apply every inclusion rule to one backup."""
    runs = runs_for_backup(session, backup.backup_id)
    chosen, conflicting, ignored = choose_verification(runs)

    if chosen is None:
        latest = runs[0] if runs else None
        return LabelDecision(
            backup_id=backup.backup_id,
            included=False,
            exclusion_reason=exclusion_for_run(latest) or EXCLUDE_NO_VERIFICATION,
            detail=(
                f"no verification of backup {backup.backup_id} reached a usable verdict"
                if runs
                else f"backup {backup.backup_id} has never been verified"
            ),
            ignored_runs=ignored,
        )

    label = label_for_run(chosen)
    if label is None:
        return LabelDecision(
            backup_id=backup.backup_id,
            included=False,
            verification=chosen,
            exclusion_reason=EXCLUDE_AMBIGUOUS_OUTCOME,
            detail=f"run {chosen.verification_id} has status {chosen.status}",
            conflicting_runs=conflicting,
            ignored_runs=ignored,
        )

    snapshot = snapshot_for(session, backup.backup_id, chosen.verification_id)
    if snapshot is None:
        if require_snapshot:
            return LabelDecision(
                backup_id=backup.backup_id,
                included=False,
                verification=chosen,
                exclusion_reason=EXCLUDE_NO_FEATURE_SNAPSHOT,
                detail=(
                    "no pre-verification feature snapshot exists, so the features "
                    "cannot be shown to predate the outcome"
                ),
                conflicting_runs=conflicting,
                ignored_runs=ignored,
            )
    else:
        captured = _aware(snapshot.captured_at)
        started = _aware(chosen.started_at) or _aware(chosen.queued_at)
        if captured is not None and started is not None and captured > started:
            # The snapshot was taken after the verification began. Its
            # features may have been influenced by the run, so the row is
            # dropped rather than used with a caveat.
            return LabelDecision(
                backup_id=backup.backup_id,
                included=False,
                verification=chosen,
                exclusion_reason=EXCLUDE_SNAPSHOT_AFTER_VERIFICATION,
                detail=(
                    f"snapshot captured at {captured.isoformat()} is later than "
                    f"verification start {started.isoformat()}"
                ),
                conflicting_runs=conflicting,
                ignored_runs=ignored,
            )

    return LabelDecision(
        backup_id=backup.backup_id,
        included=True,
        label=label,
        verification=chosen,
        conflicting_runs=conflicting,
        ignored_runs=ignored,
    )


def outcome_record(run: VerificationRun, label: int) -> dict[str, Any]:
    """The outcome row. Evaluation measurements, never model input.

    ``total_verification_duration_seconds`` is an observed cost for the
    scheduling task and the target of future cost modelling. It is not a
    predictor for the backup it measures, because it is not known until the
    verification everyone is trying to avoid has already run.
    """
    return {
        "label": label,
        "restore_failed": int(label == LABEL_UNRECOVERABLE),
        "verification_status": run.status,
        "failure_category": run.failure_category,
        "failure_is_infrastructure": int(is_infrastructure_failure(run.failure_category)),
        "database_restore_duration_seconds": run.database_restore_seconds,
        "object_restore_duration_seconds": run.object_restore_seconds,
        "validation_duration_seconds": run.validation_seconds,
        "total_verification_duration_seconds": run.duration_seconds,
        "recovery_time_seconds": run.recovery_time_seconds,
        "checks_total": run.checks_total,
        "checks_passed": run.checks_passed,
        "checks_failed": run.checks_failed,
        "checks_errored": run.checks_errored,
        "checks_skipped": run.checks_skipped,
        "backup_readable": run.backup_readable,
        "restore_succeeded": run.restore_succeeded,
        "application_recovered": run.application_recovered,
        "outcome_timestamp": (
            _aware(run.completed_at).isoformat() if run.completed_at else None
        ),
    }


def record_scenario_outcome(
    session: Session, scenario: ResearchScenario, run: VerificationRun
) -> None:
    """Write back what actually happened, next to what was expected.

    The two columns are never reconciled. A HEALTHY scenario that failed, or
    an injected fault that verified clean, is a finding worth chasing, and
    the dataset quality report counts them.
    """
    scenario.actual_outcome = run.status
    scenario.outcome_matched_expectation = run.status == scenario.expected_outcome
    scenario.verification_id = run.verification_id
    if not scenario.outcome_matched_expectation:
        note = (
            f"expected {scenario.expected_outcome}, observed {run.status}"
            f" ({run.failure_category or 'no category'})"
        )
        scenario.notes = f"{scenario.notes}\n{note}" if scenario.notes else note
    session.commit()


def conflicts_document(decision: LabelDecision) -> str | None:
    if not decision.conflicting_runs and not decision.ignored_runs:
        return None
    return json.dumps(
        {"conflicting": decision.conflicting_runs, "ignored": decision.ignored_runs},
        sort_keys=True,
    )


__all__ = [
    "LATEST_ELIGIBLE_POLICY",
    "LabelDecision",
    "choose_verification",
    "conflicts_document",
    "decide",
    "exclusion_for_run",
    "is_infrastructure_failure",
    "label_for_run",
    "outcome_record",
    "record_scenario_outcome",
    "runs_for_backup",
    "snapshot_for",
]
