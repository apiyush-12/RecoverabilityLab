"""Verification plan lifecycle, dispatch and runtime budget accounting.

Lifecycle::

    DRAFT --approve--> APPROVED --execute--> RUNNING --> COMPLETED
      |                   |                    |    \\--> PARTIALLY_COMPLETED
      |                   |                    |     \\-> FAILED
      +--cancel-----------+--cancel------------+--> CANCELLED
                                               |
                          backend restart ---> INTERRUPTED --execute--> RUNNING

Execution is a durable state machine advanced by :func:`tick`, which the
single verification-scheduler thread calls periodically. Each tick:

1. records the outcome of a dispatched item whose verification finished
   (actual duration, verdict), releases its reservation and updates the
   consumed budget;
2. if nothing is in flight, takes the next pending item in selection
   order, checks the remaining *execution* budget and the test limit,
   re-checks eligibility, and dispatches it through the existing Phase 3
   ``request_verification`` path, which the existing worker executes;
3. finalises the plan when no pending item remains.

Dispatch is sequential, one verification at a time, matching the single
shared recovery environment. The plan item is linked to its verification
run inside the transaction that creates the run, so a restart can never
leave a dispatched run the plan does not know about.

Budget semantics:

* the **planning budget** bounds the sum of *estimated* costs and is never
  exceeded at selection time;
* the **execution budget** is the same number of seconds, consumed by
  *measured* verification durations. A new item is dispatched only if its
  estimate fits what remains;
* a verification already running is never killed to honour an estimate.
  The only hard limit on one verification is the existing per-run timeout
  (``VERIFICATION_TIMEOUT_SECONDS`` plus the poll margin). A plan can
  therefore overrun its budget, and every overrun is reported.
"""
from __future__ import annotations

import json
import logging
import threading
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import Backup, VerificationPlan, VerificationPlanItem, VerificationPolicy, VerificationRun
from app.models.enums import (
    DECISION_SELECTED,
    EXECUTION_AUTOMATIC,
    ITEM_CANCELLED,
    ITEM_COMPLETED,
    ITEM_DISPATCHED,
    ITEM_PENDING,
    ITEM_SKIPPED,
    PLAN_APPROVED,
    PLAN_CANCELLED,
    PLAN_COMPLETED,
    PLAN_DRAFT,
    PLAN_FAILED,
    PLAN_INTERRUPTED,
    PLAN_MODEL_AVAILABLE,
    PLAN_PARTIALLY_COMPLETED,
    PLAN_RESERVING_STATUSES,
    PLAN_RUNNING,
    VERIFICATION_ACTIVE_STATUSES,
    VERIFICATION_FAILED,
    VERIFICATION_PASSED,
)
from app.scheduling import planning
from app.scheduling.candidates import recheck_before_dispatch, reserved_backup_ids
from app.scheduling.cost_estimation import actual_duration
from app.scheduling.policy import EffectivePolicy, PolicyError, from_record
from app.services import verification as verification_service

logger = logging.getLogger("control_plane.scheduling.execution")

SKIP_INSUFFICIENT_BUDGET = "INSUFFICIENT_EXECUTION_BUDGET"
SKIP_MAX_TESTS = "MAXIMUM_TESTS_REACHED"
SKIP_INELIGIBLE = "BECAME_INELIGIBLE"
SKIP_RUN_MISSING = "VERIFICATION_RECORD_MISSING"

_TICK_LOCK = threading.Lock()


class ExecutionError(RuntimeError):
    """Base class for plan lifecycle errors."""


class PlanNotFoundError(ExecutionError):
    pass


class PlanStateError(ExecutionError):
    """The requested transition is not valid from the plan's current state."""


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


def get_plan(session: Session, plan_id: str) -> VerificationPlan:
    plan = session.get(VerificationPlan, plan_id)
    if plan is None:
        raise PlanNotFoundError(f"verification plan {plan_id} was not found")
    return plan


def plan_items(
    session: Session, plan_id: str, *, decision: str | None = None
) -> list[VerificationPlanItem]:
    query = select(VerificationPlanItem).where(VerificationPlanItem.plan_id == plan_id)
    if decision:
        query = query.where(VerificationPlanItem.decision == decision)
    items = list(session.execute(query).scalars())
    items.sort(
        key=lambda i: (
            {"SELECTED": 0, "DEFERRED": 1, "EXCLUDED": 2}.get(i.decision, 3),
            i.selection_rank if i.selection_rank is not None else 10**6,
            i.candidate_rank if i.candidate_rank is not None else 10**6,
            i.backup_id,
        )
    )
    return items


def snapshot_policy(plan: VerificationPlan) -> EffectivePolicy:
    """Rebuild the frozen configuration the plan was generated under."""
    try:
        document = json.loads(plan.configuration_snapshot or "{}")
    except (TypeError, ValueError):
        document = {}
    fields = EffectivePolicy.__dataclass_fields__
    values = {key: value for key, value in document.items() if key in fields}
    return EffectivePolicy(**values)


# ---------------------------------------------------------------------------
# Lifecycle transitions
# ---------------------------------------------------------------------------


def approve_plan(session: Session, plan_id: str, *, now: datetime | None = None) -> VerificationPlan:
    """Approve a DRAFT and reserve its selected backups.

    Refused when the plan selects nothing, when another plan for the same
    policy is already active, when a selected backup is reserved elsewhere,
    or when a model-based plan's evidence has aged past its freshness window.
    """
    now = _aware(now) or _utcnow()
    plan = get_plan(session, plan_id)
    if plan.status != PLAN_DRAFT:
        raise PlanStateError(f"plan {plan_id} is {plan.status}; only a DRAFT can be approved")
    if plan.selected_count == 0:
        raise PlanStateError(f"plan {plan_id} selects no backups, so there is nothing to approve")
    if plan.policy_id:
        overlapping = session.execute(
            select(VerificationPlan.plan_id).where(
                VerificationPlan.policy_id == plan.policy_id,
                VerificationPlan.plan_id != plan.plan_id,
                VerificationPlan.status.in_(PLAN_RESERVING_STATUSES),
            )
        ).scalars().first()
        if overlapping:
            raise PlanStateError(
                f"plan {overlapping} for policy {plan.policy_id} is still active; finish or "
                "cancel it before approving another"
            )
    policy = snapshot_policy(plan)
    if plan.model_status == PLAN_MODEL_AVAILABLE:
        age = now - (_aware(plan.created_at) or now)
        if age > timedelta(minutes=policy.prediction_max_age_minutes):
            raise PlanStateError(
                f"plan {plan_id} was generated {int(age.total_seconds() // 60)} minutes ago, "
                f"beyond the {policy.prediction_max_age_minutes}-minute prediction freshness "
                "window; generate a new plan"
            )

    selected = plan_items(session, plan_id, decision=DECISION_SELECTED)
    taken = reserved_backup_ids(session, exclude_plan_id=plan_id)
    clash = sorted(i.backup_id for i in selected if i.backup_id in taken)
    if clash:
        raise PlanStateError(f"backup(s) {clash} are reserved by another active plan")
    for item in selected:
        item.reservation_active = True
        item.execution_status = ITEM_PENDING
    plan.status = PLAN_APPROVED
    plan.approved_at = now
    plan.status_detail = f"approved; {len(selected)} backup(s) reserved"
    try:
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise PlanStateError(
            "a selected backup was reserved by another plan at the same moment"
        ) from exc
    session.refresh(plan)
    logger.info("Verification plan approved", extra={"context": {"plan_id": plan_id}})
    return plan


def start_execution(
    session: Session, plan_id: str, *, now: datetime | None = None
) -> VerificationPlan:
    """Mark an APPROVED (or INTERRUPTED) plan RUNNING.

    Dispatch itself is done by the verification-scheduler thread, the single
    owner of plan execution, so two callers cannot dispatch the same item.
    """
    now = _aware(now) or _utcnow()
    plan = get_plan(session, plan_id)
    if plan.status not in (PLAN_APPROVED, PLAN_INTERRUPTED):
        raise PlanStateError(
            f"plan {plan_id} is {plan.status}; only an APPROVED or INTERRUPTED plan can be "
            "executed"
        )
    resumed = plan.status == PLAN_INTERRUPTED
    plan.status = PLAN_RUNNING
    plan.started_at = plan.started_at or now
    plan.status_detail = (
        "execution resumed after an interruption"
        if resumed
        else "execution started; items are dispatched one at a time"
    )
    session.commit()
    session.refresh(plan)
    logger.info(
        "Verification plan execution started",
        extra={"context": {"plan_id": plan_id, "resumed": resumed}},
    )
    return plan


def cancel_plan(
    session: Session, plan_id: str, *, reason: str | None = None, now: datetime | None = None
) -> VerificationPlan:
    """Stop further dispatch and release pending reservations.

    A verification already running is left to finish safely; its outcome is
    still recorded against the cancelled plan.
    """
    now = _aware(now) or _utcnow()
    plan = get_plan(session, plan_id)
    if plan.status not in (PLAN_DRAFT, PLAN_APPROVED, PLAN_RUNNING, PLAN_INTERRUPTED):
        raise PlanStateError(f"plan {plan_id} is {plan.status} and cannot be cancelled")
    for item in plan_items(session, plan_id, decision=DECISION_SELECTED):
        if item.execution_status == ITEM_PENDING:
            item.execution_status = ITEM_CANCELLED
            item.reservation_active = False
            item.execution_detail = "plan cancelled before dispatch"
    plan.status = PLAN_CANCELLED
    plan.cancelled_at = now
    plan.status_detail = f"cancelled: {reason}" if reason else "cancelled by an operator"
    _recount(session, plan)
    session.commit()
    session.refresh(plan)
    logger.info("Verification plan cancelled", extra={"context": {"plan_id": plan_id}})
    return plan


def recover_interrupted_plans(session: Session) -> int:
    """After a restart, RUNNING plans become INTERRUPTED.

    Reservations are kept, so no other plan grabs the pending backups, and an
    operator resumes with ``execute`` or releases them with ``cancel``. The
    in-flight verification itself is closed out by Phase 3 restart recovery
    as INTERRUPTED (inconclusive), and the next tick records that outcome.
    """
    running = list(
        session.execute(
            select(VerificationPlan).where(VerificationPlan.status == PLAN_RUNNING)
        ).scalars()
    )
    for plan in running:
        plan.status = PLAN_INTERRUPTED
        plan.status_detail = (
            "the backend restarted while this plan was running; resume it with execute or "
            "release its reservations with cancel"
        )
    if running:
        session.commit()
        logger.warning(
            "Running verification plans marked INTERRUPTED after restart",
            extra={"context": {"plan_ids": [p.plan_id for p in running]}},
        )
    return len(running)


# ---------------------------------------------------------------------------
# Accounting
# ---------------------------------------------------------------------------


def _recount(session: Session, plan: VerificationPlan) -> None:
    session.flush()
    items = plan_items(session, plan.plan_id, decision=DECISION_SELECTED)
    finished = [i for i in items if i.execution_status == ITEM_COMPLETED]
    plan.completed_count = len(finished)
    plan.passed_count = sum(1 for i in finished if i.verification_outcome == VERIFICATION_PASSED)
    plan.failed_count = sum(1 for i in finished if i.verification_outcome == VERIFICATION_FAILED)
    plan.inconclusive_count = len(finished) - plan.passed_count - plan.failed_count
    plan.skipped_count = sum(1 for i in items if i.execution_status == ITEM_SKIPPED)
    consumed = sum(float(i.actual_cost_seconds or 0.0) for i in finished)
    plan.actual_consumed_seconds = round(consumed, 3)
    plan.budget_overrun_seconds = round(max(0.0, consumed - float(plan.budget_seconds)), 3)


def remaining_execution_budget(plan: VerificationPlan) -> float:
    """Seconds left of the execution budget; negative after an overrun."""
    return round(float(plan.budget_seconds) - float(plan.actual_consumed_seconds or 0.0), 3)


def _record_outcome(
    session: Session, plan: VerificationPlan, item: VerificationPlanItem, run: VerificationRun
) -> None:
    item.verification_outcome = run.status
    item.actual_cost_seconds = actual_duration(run)
    item.execution_status = ITEM_COMPLETED
    item.finished_at = _aware(run.completed_at) or _utcnow()
    item.reservation_active = False
    estimate = item.estimated_cost_seconds
    if item.actual_cost_seconds is not None and estimate is not None:
        delta = item.actual_cost_seconds - estimate
        item.execution_detail = (
            f"verification {run.verification_id} finished {run.status}; measured "
            f"{item.actual_cost_seconds:.1f}s against an estimate of {estimate:.1f}s "
            f"({'+' if delta >= 0 else ''}{delta:.1f}s)"
        )
    else:
        item.execution_detail = f"verification {run.verification_id} finished {run.status}"
    _recount(session, plan)
    logger.info(
        "Plan item outcome recorded",
        extra={
            "context": {
                "plan_id": plan.plan_id,
                "backup_id": item.backup_id,
                "verification_id": run.verification_id,
                "outcome": run.status,
                "actual_seconds": item.actual_cost_seconds,
                "estimated_seconds": estimate,
            }
        },
    )


def _skip(item: VerificationPlanItem, code: str, detail: str) -> None:
    item.execution_status = ITEM_SKIPPED
    item.reservation_active = False
    item.execution_detail = f"{code}: {detail}"
    reasons = json.loads(item.decision_reasons or "[]")
    if code not in reasons:
        reasons.append(code)
    item.decision_reasons = json.dumps(reasons)


def _finalise(session: Session, plan: VerificationPlan, now: datetime) -> None:
    _recount(session, plan)
    if plan.completed_count == 0:
        plan.status = PLAN_FAILED
        plan.error_message = "no selected backup could be verified"
    elif plan.skipped_count == 0 and plan.inconclusive_count == 0:
        plan.status = PLAN_COMPLETED
    else:
        plan.status = PLAN_PARTIALLY_COMPLETED
    plan.completed_at = now
    overrun = (
        f"; budget overrun {plan.budget_overrun_seconds:.1f}s"
        if plan.budget_overrun_seconds > 0
        else ""
    )
    plan.status_detail = (
        f"{plan.completed_count} verified ({plan.passed_count} passed, {plan.failed_count} "
        f"failed, {plan.inconclusive_count} inconclusive), {plan.skipped_count} skipped; "
        f"{plan.actual_consumed_seconds:.1f}s of {plan.budget_seconds}s consumed{overrun}"
    )
    logger.info(
        "Verification plan finished",
        extra={
            "context": {
                "plan_id": plan.plan_id,
                "status": plan.status,
                "consumed_seconds": plan.actual_consumed_seconds,
                "budget_seconds": plan.budget_seconds,
                "overrun_seconds": plan.budget_overrun_seconds,
            }
        },
    )


# ---------------------------------------------------------------------------
# The execution tick
# ---------------------------------------------------------------------------


def _advance(session: Session, plan: VerificationPlan, now: datetime) -> str:
    selected = plan_items(session, plan.plan_id, decision=DECISION_SELECTED)

    in_flight = False
    for item in selected:
        if item.execution_status != ITEM_DISPATCHED:
            continue
        run = session.get(VerificationRun, item.verification_id) if item.verification_id else None
        if run is None:
            _skip(item, SKIP_RUN_MISSING, "the dispatched verification record is missing")
            _recount(session, plan)
        elif run.status in VERIFICATION_ACTIVE_STATUSES:
            in_flight = True
        else:
            _record_outcome(session, plan, item, run)
    if in_flight:
        session.commit()
        return "WAITING_FOR_VERIFICATION"
    if plan.status != PLAN_RUNNING:
        _recount(session, plan)
        session.commit()
        return "NOT_RUNNING"

    policy = snapshot_policy(plan)
    for item in selected:
        if item.execution_status != ITEM_PENDING:
            continue
        started = sum(1 for i in selected if i.execution_status in (ITEM_DISPATCHED, ITEM_COMPLETED))
        if started >= plan.maximum_tests:
            _skip(item, SKIP_MAX_TESTS, f"the plan's limit of {plan.maximum_tests} tests is reached")
            continue
        remaining = remaining_execution_budget(plan)
        estimate = float(item.estimated_cost_seconds or 0.0)
        if estimate > remaining:
            _skip(
                item,
                SKIP_INSUFFICIENT_BUDGET,
                f"estimated {estimate:.1f}s but only {max(remaining, 0.0):.1f}s of the "
                "execution budget remains",
            )
            continue
        backup = session.get(Backup, item.backup_id)
        eligible, reasons = recheck_before_dispatch(session, backup, policy, plan.plan_id)
        if not eligible:
            _skip(item, SKIP_INELIGIBLE, ", ".join(reasons))
            continue

        busy = verification_service.any_active_run(session)
        if busy is not None:
            item.execution_detail = (
                f"waiting: verification {busy.verification_id} is using the recovery "
                "environment"
            )
            session.commit()
            return "WAITING_FOR_ENVIRONMENT"
        # Re-read only the status, in case an operator cancelled meanwhile.
        session.flush()
        current = session.execute(
            select(VerificationPlan.status).where(VerificationPlan.plan_id == plan.plan_id)
        ).scalar_one()
        if current != PLAN_RUNNING:
            session.commit()
            return "NOT_RUNNING"

        def link(run: VerificationRun, item: VerificationPlanItem = item) -> None:
            item.verification_id = run.verification_id
            item.execution_status = ITEM_DISPATCHED
            item.dispatched_at = now
            item.execution_detail = f"dispatched as verification {run.verification_id}"

        try:
            run, job = verification_service.request_verification(
                session, backup, trigger_type="SCHEDULED", before_commit=link
            )
        except verification_service.VerificationConflictError as exc:
            session.rollback()
            item.execution_detail = f"waiting: {exc}"
            session.commit()
            return "WAITING_FOR_ENVIRONMENT"
        except verification_service.VerificationRequestError as exc:
            session.rollback()
            _skip(item, SKIP_INELIGIBLE, str(exc))
            _recount(session, plan)
            session.commit()
            continue
        logger.info(
            "Plan item dispatched",
            extra={
                "context": {
                    "plan_id": plan.plan_id,
                    "backup_id": item.backup_id,
                    "verification_id": run.verification_id,
                    "job_id": job.job_id,
                    "estimated_seconds": estimate,
                    "remaining_budget_seconds": remaining,
                }
            },
        )
        return "DISPATCHED"

    _finalise(session, plan, now)
    session.commit()
    return "FINALISED"


def tick(session: Session, *, now: datetime | None = None) -> dict[str, Any]:
    """Advance every plan that has work in flight or pending.

    Guarded by a process lock so overlapping calls cannot double-dispatch.
    """
    if not _TICK_LOCK.acquire(blocking=False):
        return {"skipped": True, "reason": "another tick is in progress"}
    try:
        now = _aware(now) or _utcnow()
        dispatched_plan_ids = set(
            session.execute(
                select(VerificationPlanItem.plan_id).where(
                    VerificationPlanItem.execution_status == ITEM_DISPATCHED
                )
            ).scalars()
        )
        plans = list(
            session.execute(
                select(VerificationPlan)
                .where(
                    (VerificationPlan.status == PLAN_RUNNING)
                    | VerificationPlan.plan_id.in_(dispatched_plan_ids)
                )
                .order_by(VerificationPlan.created_at, VerificationPlan.plan_id)
            ).scalars()
        )
        outcome: dict[str, str] = {}
        for plan in plans:
            try:
                outcome[plan.plan_id] = _advance(session, plan, now)
            except Exception:  # noqa: BLE001 - one plan must not stop the others
                logger.exception(
                    "Advancing a verification plan failed",
                    extra={"context": {"plan_id": plan.plan_id}},
                )
                session.rollback()
                outcome[plan.plan_id] = "ERROR"
        return {"skipped": False, "plans": outcome}
    finally:
        _TICK_LOCK.release()


# ---------------------------------------------------------------------------
# Periodic plan generation
# ---------------------------------------------------------------------------


def generate_scheduled_plans(session: Session, *, now: datetime | None = None) -> list[str]:
    """Generate plans for enabled policies whose interval has elapsed.

    A policy with a plan still awaiting approval or still executing is
    skipped, so cycles never pile up overlapping plans. No plan is created
    when nothing is eligible. AUTOMATIC policies are approved and started
    only when the deployment allows automatic execution.
    """
    settings = get_settings()
    now = _aware(now) or _utcnow()
    created: list[str] = []
    policies = list(
        session.execute(
            select(VerificationPolicy).where(VerificationPolicy.enabled.is_(True))
        ).scalars()
    )
    for record in policies:
        last = _aware(record.last_scheduled_at)
        if last is not None and now - last < timedelta(minutes=record.schedule_interval_minutes):
            continue
        busy = session.execute(
            select(VerificationPlan.plan_id).where(
                VerificationPlan.policy_id == record.policy_id,
                VerificationPlan.status.in_((PLAN_DRAFT, *PLAN_RESERVING_STATUSES)),
            )
        ).scalars().first()
        if busy:
            logger.info(
                "Scheduled verification plan skipped: previous plan still open",
                extra={"context": {"policy_id": record.policy_id, "open_plan_id": busy}},
            )
            continue
        try:
            draft = planning.compute(session, from_record(record), now=now)
        except (PolicyError, planning.PlanningError) as exc:
            record.last_scheduled_at = now
            session.commit()
            logger.warning(
                "Scheduled verification plan could not be generated",
                extra={"context": {"policy_id": record.policy_id, "error": str(exc)}},
            )
            continue
        record.last_scheduled_at = now
        if not draft.pool.eligible:
            session.commit()
            logger.info(
                "Scheduled verification cycle found no eligible backups",
                extra={"context": {"policy_id": record.policy_id}},
            )
            continue
        plan = planning.persist(session, draft, trigger_type="SCHEDULED")
        record = session.get(VerificationPolicy, record.policy_id)
        record.last_scheduled_at = now
        session.commit()
        created.append(plan.plan_id)
        automatic = (
            record.execution_mode == EXECUTION_AUTOMATIC
            and settings.scheduling_automatic_execution_allowed
            and plan.selected_count > 0
        )
        if automatic:
            try:
                approve_plan(session, plan.plan_id, now=now)
                start_execution(session, plan.plan_id, now=now)
            except PlanStateError as exc:
                logger.warning(
                    "Automatic plan could not be started",
                    extra={"context": {"plan_id": plan.plan_id, "error": str(exc)}},
                )
        logger.info(
            "Scheduled verification plan generated",
            extra={
                "context": {
                    "policy_id": record.policy_id,
                    "plan_id": plan.plan_id,
                    "actual_strategy": plan.actual_strategy,
                    "automatic_execution": automatic,
                }
            },
        )
    return created


__all__ = [
    "ExecutionError",
    "PlanNotFoundError",
    "PlanStateError",
    "SKIP_INELIGIBLE",
    "SKIP_INSUFFICIENT_BUDGET",
    "approve_plan",
    "cancel_plan",
    "generate_scheduled_plans",
    "get_plan",
    "plan_items",
    "recover_interrupted_plans",
    "remaining_execution_budget",
    "snapshot_policy",
    "start_execution",
    "tick",
]
