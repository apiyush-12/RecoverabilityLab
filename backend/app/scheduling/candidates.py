"""Verification candidate discovery and eligibility.

A candidate is a completed backup that a plan *may* select. Eligibility is
decided here, once, and the same function is used again immediately before
dispatch so that a backup that changed state after planning is caught.

Eligible:

* status COMPLETED, with a recorded manifest;
* belongs to a registered application inside the policy scope;
* not a research fixture, and not a research workload backup unless the
  policy explicitly includes them (which needs research mode);
* not currently being verified, and not reserved by another active plan;
* one of: never tested; INCONCLUSIVE and past the inconclusive retest
  interval; VERIFICATION_FAILED and past the failed retest interval;
  VERIFIED with evidence older than the verified retest interval.

A recently verified backup is excluded, not retested on every cycle.
Every excluded backup keeps its reason.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import (
    Application,
    Backup,
    ResearchScenario,
    VerificationPlanItem,
    VerificationRun,
)
from app.models.enums import (
    BACKUP_COMPLETED,
    READINESS_INCONCLUSIVE,
    READINESS_UNTESTED,
    READINESS_VERIFICATION_FAILED,
    READINESS_VERIFIED,
    READINESS_VERIFYING,
    RESEARCH_BACKUP_ID_PREFIX,
    RESEARCH_REPOSITORY_ROOT,
    VERIFICATION_ACTIVE_STATUSES,
    VERIFICATION_FAILED,
    VERIFICATION_PASSED,
)
from app.scheduling.cost_estimation import CostEstimate, DurationHistory, estimate_from_history
from app.scheduling.policy import EffectivePolicy
from app.scheduling.scoring import (
    Urgency,
    dependency_indicator,
    normalise_criticality,
    rule_findings,
    verification_urgency,
)

# Exclusion reasons.
EXCLUDE_NOT_COMPLETED = "BACKUP_NOT_COMPLETED"
EXCLUDE_NO_MANIFEST = "NO_MANIFEST_REFERENCE"
EXCLUDE_APPLICATION_UNREGISTERED = "APPLICATION_NOT_REGISTERED"
EXCLUDE_RESEARCH_FIXTURE = "RESEARCH_FIXTURE"
EXCLUDE_RESEARCH_BACKUP = "RESEARCH_WORKLOAD_BACKUP"
EXCLUDE_CURRENTLY_VERIFYING = "CURRENTLY_VERIFYING"
EXCLUDE_RESERVED = "RESERVED_BY_ACTIVE_PLAN"
EXCLUDE_RECENTLY_VERIFIED = "RECENTLY_VERIFIED"
EXCLUDE_FAILED_RETEST_NOT_DUE = "FAILED_RETEST_NOT_DUE"
EXCLUDE_INCONCLUSIVE_RETEST_NOT_DUE = "INCONCLUSIVE_RETEST_NOT_DUE"
EXCLUDE_CANDIDATE_LIMIT = "CANDIDATE_LIMIT_REACHED"

# Eligibility reasons.
ELIGIBLE_UNTESTED = "NEVER_VERIFIED"
ELIGIBLE_STALE = "STALE_VERIFICATION_EVIDENCE"
ELIGIBLE_RETEST_FAILED = "RETEST_AFTER_FAILURE"
ELIGIBLE_RETEST_INCONCLUSIVE = "RETEST_AFTER_INCONCLUSIVE"

RESEARCH_DATABASE_REFS = frozenset({"research_postgres"})
RESEARCH_STORAGE_REFS = frozenset({"research_s3"})
RESEARCH_HEALTH_REFS = frozenset({"research_app_health"})

SECONDS_PER_HOUR = 3600.0


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


def _hours(later: datetime, earlier: datetime | None) -> float | None:
    earlier = _aware(earlier)
    if earlier is None:
        return None
    return max(0.0, (later - earlier).total_seconds() / SECONDS_PER_HOUR)


@dataclass
class CandidateRecord:
    """Everything known about one backup at planning time."""

    backup_id: str
    application_id: str
    application_name: str | None
    criticality_label: str | None
    criticality: float
    criticality_known: bool
    backup_created_at: datetime | None
    verification_status: str
    last_verification_at: datetime | None
    last_verified_at: datetime | None
    research: bool
    eligible: bool = False
    eligibility_reasons: list[str] = field(default_factory=list)
    exclusion_reasons: list[str] = field(default_factory=list)
    age_hours: float | None = None
    staleness_hours: float | None = None
    urgency: Urgency | None = None
    dependency_indicator: float | None = None
    dependency_detail: dict[str, Any] = field(default_factory=dict)
    rule_findings: tuple[str, ...] = ()
    cost: CostEstimate | None = None
    # Filled by planning when a model-based strategy runs.
    prediction: dict[str, Any] | None = None

    @property
    def never_proven(self) -> bool:
        return self.verification_status in (READINESS_UNTESTED, READINESS_INCONCLUSIVE)


@dataclass
class CandidatePool:
    as_of: datetime
    eligible: list[CandidateRecord]
    excluded: list[CandidateRecord]
    out_of_scope_count: int = 0
    # Backups that are not recovery points at all (QUEUED, RUNNING, FAILED).
    incomplete_backup_count: int = 0

    @property
    def total(self) -> int:
        return len(self.eligible) + len(self.excluded)


# ---------------------------------------------------------------------------
# Classification helpers
# ---------------------------------------------------------------------------


def is_research_application(application: Application | None) -> bool:
    if application is None:
        return False
    return (
        application.database_connection_ref in RESEARCH_DATABASE_REFS
        or application.storage_connection_ref in RESEARCH_STORAGE_REFS
        or application.health_check_ref in RESEARCH_HEALTH_REFS
    )


def is_research_fixture(backup: Backup) -> bool:
    """A damaged or derived lab copy built by the research framework."""
    return backup.backup_id.startswith(RESEARCH_BACKUP_ID_PREFIX) or (
        backup.repository_prefix or ""
    ).startswith(f"{RESEARCH_REPOSITORY_ROOT}/")


def reserved_backup_ids(session: Session, *, exclude_plan_id: str | None = None) -> set[str]:
    query = select(VerificationPlanItem.backup_id).where(
        VerificationPlanItem.reservation_active.is_(True)
    )
    if exclude_plan_id:
        query = query.where(VerificationPlanItem.plan_id != exclude_plan_id)
    return set(session.execute(query).scalars())


def research_backup_ids(session: Session) -> set[str]:
    return {
        backup_id
        for backup_id in session.execute(select(ResearchScenario.backup_id)).scalars()
        if backup_id
    }


def actively_verifying_ids(session: Session) -> set[str]:
    return set(
        session.execute(
            select(VerificationRun.backup_id).where(
                VerificationRun.status.in_(VERIFICATION_ACTIVE_STATUSES)
            )
        ).scalars()
    )


def application_latest_verdicts(session: Session) -> dict[str, tuple[datetime, str]]:
    """Latest conclusive verdict per application: (completed_at, status)."""
    rows = session.execute(
        select(VerificationRun.application_id, VerificationRun.completed_at,
               VerificationRun.status)
        .where(
            VerificationRun.status.in_((VERIFICATION_PASSED, VERIFICATION_FAILED)),
            VerificationRun.completed_at.is_not(None),
        )
        .order_by(VerificationRun.completed_at.desc())
    ).all()
    latest: dict[str, tuple[datetime, str]] = {}
    for application_id, completed_at, status in rows:
        latest.setdefault(application_id, (_aware(completed_at), status))
    return latest


def retest_state(
    backup: Backup, policy: EffectivePolicy, now: datetime
) -> tuple[bool, str, float]:
    """(eligible, reason, reference_hours) from verification readiness alone."""
    status = backup.verification_status
    if status == READINESS_VERIFYING:
        return False, EXCLUDE_CURRENTLY_VERIFYING, float(policy.maximum_deferral_hours)
    if status == READINESS_UNTESTED:
        return True, ELIGIBLE_UNTESTED, float(policy.maximum_deferral_hours)
    last_run = _hours(now, backup.last_verification_at)
    if status == READINESS_VERIFIED:
        interval = float(policy.verified_backup_retest_interval_hours)
        evidence_age = _hours(now, backup.last_verified_at or backup.last_verification_at)
        if evidence_age is not None and evidence_age < interval:
            return False, EXCLUDE_RECENTLY_VERIFIED, interval
        return True, ELIGIBLE_STALE, interval
    if status == READINESS_VERIFICATION_FAILED:
        interval = float(policy.failed_backup_retest_interval_hours)
        if last_run is not None and last_run < interval:
            return False, EXCLUDE_FAILED_RETEST_NOT_DUE, interval
        return True, ELIGIBLE_RETEST_FAILED, interval
    if status == READINESS_INCONCLUSIVE:
        interval = float(policy.inconclusive_retest_interval_hours)
        if last_run is not None and last_run < interval:
            return False, EXCLUDE_INCONCLUSIVE_RETEST_NOT_DUE, interval
        return True, ELIGIBLE_RETEST_INCONCLUSIVE, interval
    # An unknown readiness value is not something to guess about.
    return False, EXCLUDE_CURRENTLY_VERIFYING, float(policy.maximum_deferral_hours)


@dataclass
class EligibilityContext:
    """Lookups shared by every eligibility check in one pass."""

    now: datetime
    applications: dict[str, Application]
    reserved: set[str]
    verifying: set[str]
    research_backups: set[str]


def load_context(
    session: Session, now: datetime, *, exclude_plan_id: str | None = None
) -> EligibilityContext:
    return EligibilityContext(
        now=now,
        applications={a.application_id: a for a in session.execute(select(Application)).scalars()},
        reserved=reserved_backup_ids(session, exclude_plan_id=exclude_plan_id),
        verifying=actively_verifying_ids(session),
        research_backups=research_backup_ids(session),
    )


def check_eligibility(
    backup: Backup, policy: EffectivePolicy, context: EligibilityContext
) -> tuple[bool, list[str], list[str], float]:
    """Return (eligible, eligibility_reasons, exclusion_reasons, reference_hours)."""
    exclusions: list[str] = []
    application = context.applications.get(backup.application_id)
    if backup.status != BACKUP_COMPLETED:
        exclusions.append(EXCLUDE_NOT_COMPLETED)
    if not backup.manifest_location:
        exclusions.append(EXCLUDE_NO_MANIFEST)
    if application is None:
        exclusions.append(EXCLUDE_APPLICATION_UNREGISTERED)
    if is_research_fixture(backup):
        exclusions.append(EXCLUDE_RESEARCH_FIXTURE)
    elif (
        is_research_application(application) or backup.backup_id in context.research_backups
    ) and not policy.include_research_backups:
        exclusions.append(EXCLUDE_RESEARCH_BACKUP)
    if backup.backup_id in context.verifying:
        exclusions.append(EXCLUDE_CURRENTLY_VERIFYING)
    if backup.backup_id in context.reserved:
        exclusions.append(EXCLUDE_RESERVED)
    retest_ok, reason, reference = retest_state(backup, policy, context.now)
    eligibility: list[str] = []
    if retest_ok:
        eligibility.append(reason)
    elif reason not in exclusions:
        exclusions.append(reason)
    return (not exclusions), eligibility, exclusions, reference


# ---------------------------------------------------------------------------
# Discovery
# ---------------------------------------------------------------------------


def _previous_schema(session: Session, backup: Backup) -> str | None:
    if not backup.previous_backup_id:
        return None
    previous = session.get(Backup, backup.previous_backup_id)
    return previous.application_schema_version if previous else None


def _schema_changed(session: Session, backup: Backup) -> bool | None:
    previous = _previous_schema(session, backup)
    if previous is None or backup.application_schema_version is None:
        return None
    return previous != backup.application_schema_version


def _protected_services(backup: Backup) -> int:
    # The database always counts; object storage when objects were captured.
    return 1 + int((backup.file_count or 0) > 0)


def build_record(
    session: Session,
    backup: Backup,
    policy: EffectivePolicy,
    context: EligibilityContext,
    *,
    history: DurationHistory | None,
    latest_verdicts: dict[str, tuple[datetime, str]],
) -> CandidateRecord:
    now = context.now
    application = context.applications.get(backup.application_id)
    label = application.criticality if application else backup.application_criticality
    criticality, known = normalise_criticality(label)
    eligible, reasons, exclusions, reference = check_eligibility(backup, policy, context)
    record = CandidateRecord(
        backup_id=backup.backup_id,
        application_id=backup.application_id,
        application_name=application.name if application else None,
        criticality_label=label,
        criticality=criticality,
        criticality_known=known,
        backup_created_at=_aware(backup.completed_at or backup.created_at),
        verification_status=backup.verification_status,
        last_verification_at=_aware(backup.last_verification_at),
        last_verified_at=_aware(backup.last_verified_at),
        research=is_research_fixture(backup) or is_research_application(application),
        eligible=eligible,
        eligibility_reasons=reasons,
        exclusion_reasons=exclusions,
    )
    if not eligible:
        return record

    record.age_hours = _hours(now, record.backup_created_at)
    record.staleness_hours = (
        _hours(now, record.last_verification_at)
        if record.last_verification_at is not None
        else record.age_hours
    )
    verdict = latest_verdicts.get(backup.application_id)
    record.urgency = verification_urgency(
        staleness_hours=record.staleness_hours,
        reference_hours=reference,
        application_hours_since_verdict=_hours(now, verdict[0]) if verdict else None,
        maximum_deferral_hours=float(policy.maximum_deferral_hours),
        never_proven=record.never_proven,
    )
    schema_changed = _schema_changed(session, backup)
    # The planner does not read manifests from the repository, so metadata
    # disagreement counts are genuinely unknown here and left out.
    record.dependency_indicator, record.dependency_detail = dependency_indicator(
        schema_version_changed=schema_changed,
        protected_services=_protected_services(backup),
        metadata_mismatch_count=None,
    )
    record.rule_findings = rule_findings(
        warning_count=backup.warning_count,
        previous_verification_unsuccessful=backup.verification_status
        in (READINESS_VERIFICATION_FAILED, READINESS_INCONCLUSIVE),
        size_change_pct=(
            backup.size_change_ratio * 100.0 if backup.size_change_ratio is not None else None
        ),
        object_count_decreased=(
            backup.file_count_change < 0 if backup.file_count_change is not None else None
        ),
        schema_version_changed=schema_changed,
        application_recent_failure=(verdict[1] == VERIFICATION_FAILED) if verdict else None,
        deterministic_finding=None,
    )
    if history is not None:
        record.cost = estimate_from_history(
            history,
            application_id=backup.application_id,
            total_size_bytes=backup.total_size_bytes,
            file_count=backup.file_count,
            minimum_seconds=float(policy.minimum_estimated_test_cost_seconds),
        )
    return record


def discover(
    session: Session,
    policy: EffectivePolicy,
    *,
    now: datetime | None = None,
    history: DurationHistory | None = None,
    exclude_plan_id: str | None = None,
) -> CandidatePool:
    """One consistent candidate snapshot for one plan.

    Reads every backup in scope in a single query, then classifies each.
    The pool is capped at ``maximum_candidate_count`` *before* any strategy
    sees it, keeping the most stale candidates, so every strategy receives
    the same pool.
    """
    now = _aware(now) or _utcnow()
    context = load_context(session, now, exclude_plan_id=exclude_plan_id)
    latest = application_latest_verdicts(session)
    query = select(Backup).order_by(Backup.created_at, Backup.backup_id)
    scope = set(policy.application_scope or [])
    backups = list(session.execute(query).scalars())

    eligible: list[CandidateRecord] = []
    excluded: list[CandidateRecord] = []
    out_of_scope = 0
    incomplete = 0
    for backup in backups:
        if scope and backup.application_id not in scope:
            out_of_scope += 1
            continue
        # FAILED/QUEUED/RUNNING backups are not recovery points; they are
        # counted rather than listed so they do not bury real exclusions.
        if backup.status != BACKUP_COMPLETED:
            incomplete += 1
            continue
        record = build_record(
            session, backup, policy, context, history=history, latest_verdicts=latest
        )
        (eligible if record.eligible else excluded).append(record)

    limit = policy.maximum_candidate_count
    if len(eligible) > limit:
        eligible.sort(
            key=lambda r: (
                not (r.urgency and r.urgency.overdue),
                -(r.staleness_hours or 0.0),
                r.backup_id,
            )
        )
        for record in eligible[limit:]:
            record.eligible = False
            record.exclusion_reasons.append(EXCLUDE_CANDIDATE_LIMIT)
            excluded.append(record)
        eligible = eligible[:limit]
    eligible.sort(key=lambda r: r.backup_id)
    return CandidatePool(as_of=now, eligible=eligible, excluded=excluded,
                         out_of_scope_count=out_of_scope, incomplete_backup_count=incomplete)


def recheck_before_dispatch(
    session: Session, backup: Backup | None, policy: EffectivePolicy, plan_id: str
) -> tuple[bool, list[str]]:
    """Re-run eligibility immediately before dispatch.

    The plan's own reservation is ignored; everything else is checked
    exactly as at planning time.
    """
    if backup is None:
        return False, ["BACKUP_NO_LONGER_EXISTS"]
    context = load_context(session, _utcnow(), exclude_plan_id=plan_id)
    eligible, _reasons, exclusions, _ref = check_eligibility(backup, policy, context)
    return eligible, exclusions


__all__ = [
    "CandidatePool",
    "CandidateRecord",
    "EXCLUDE_CANDIDATE_LIMIT",
    "EXCLUDE_CURRENTLY_VERIFYING",
    "EXCLUDE_RECENTLY_VERIFIED",
    "EXCLUDE_RESEARCH_BACKUP",
    "EXCLUDE_RESEARCH_FIXTURE",
    "EXCLUDE_RESERVED",
    "check_eligibility",
    "discover",
    "is_research_application",
    "is_research_fixture",
    "recheck_before_dispatch",
    "retest_state",
]
