"""Shaping scheduling records for the API and the CLI.

The API layer should not know how a plan stores its JSON columns, and the
planning internals should not know about HTTP. Everything in between is
here, including the execution report and the scheduler status summary.
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import VerificationPlan, VerificationPlanItem, VerificationPolicy
from app.models.enums import (
    DECISION_DEFERRED,
    DECISION_EXCLUDED,
    DECISION_SELECTED,
    ML_STRATEGIES,
    PLAN_STATUSES,
    SCHEDULING_STRATEGIES,
)
from app.scheduling import execution, planning
from app.scheduling.algorithms import describe_strategies
from app.scheduling.candidates import CandidateRecord
from app.scheduling.explanations import DEFERRED_DISCLAIMER, SELECTED_DISCLAIMER
from app.scheduling.policy import EffectivePolicy, defaults, from_record, get_policy, with_overrides


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def _loads(payload: str | None, default: Any) -> Any:
    if not payload:
        return default
    try:
        return json.loads(payload)
    except (TypeError, ValueError):
        return default


def resolve_policy(
    session: Session, policy_id: str | None, overrides: dict[str, Any] | None
) -> EffectivePolicy:
    base = from_record(get_policy(session, policy_id)) if policy_id else defaults()
    return with_overrides(base, overrides)


# ---------------------------------------------------------------------------
# Plans
# ---------------------------------------------------------------------------


def plan_to_dict(plan: VerificationPlan) -> dict[str, Any]:
    return {
        "plan_id": plan.plan_id,
        "policy_id": plan.policy_id,
        "trigger_type": plan.trigger_type,
        "requested_strategy": plan.requested_strategy,
        "actual_strategy": plan.actual_strategy,
        "ai_assisted": plan.actual_strategy in ML_STRATEGIES,
        "fallback_used": plan.actual_strategy != plan.requested_strategy,
        "fallback_reason": plan.fallback_reason,
        "model_status": plan.model_status,
        "model_id": plan.model_id,
        "model_version": plan.model_version,
        "feature_schema_version": plan.feature_schema_version,
        "selection_method": plan.selection_method,
        "random_seed": plan.random_seed,
        "execution_mode": plan.execution_mode,
        "application_scope": _loads(plan.application_scope, None),
        "configuration_version": plan.configuration_version,
        "scheduler_version": plan.scheduler_version,
        "budget_seconds": plan.budget_seconds,
        "maximum_tests": plan.maximum_tests,
        "estimated_used_seconds": plan.estimated_total_cost_seconds,
        "estimated_remaining_seconds": plan.estimated_remaining_seconds,
        "actual_consumed_seconds": plan.actual_consumed_seconds,
        "remaining_execution_seconds": execution.remaining_execution_budget(plan),
        "budget_overrun_seconds": plan.budget_overrun_seconds,
        "candidate_count": plan.candidate_count,
        "eligible_count": plan.eligible_count,
        "selected_count": plan.selected_count,
        "deferred_count": plan.deferred_count,
        "excluded_count": plan.excluded_count,
        "completed_count": plan.completed_count,
        "passed_count": plan.passed_count,
        "failed_count": plan.failed_count,
        "inconclusive_count": plan.inconclusive_count,
        "skipped_count": plan.skipped_count,
        "status": plan.status,
        "status_detail": plan.status_detail,
        "error_message": plan.error_message,
        "created_at": _iso(plan.created_at),
        "approved_at": _iso(plan.approved_at),
        "started_at": _iso(plan.started_at),
        "completed_at": _iso(plan.completed_at),
        "cancelled_at": _iso(plan.cancelled_at),
    }


def plan_detail(plan: VerificationPlan) -> dict[str, Any]:
    detail = plan_to_dict(plan)
    detail["configuration_snapshot"] = _loads(plan.configuration_snapshot, {})
    return detail


def item_to_dict(item: VerificationPlanItem) -> dict[str, Any]:
    return {
        "item_id": item.id,
        "plan_id": item.plan_id,
        "backup_id": item.backup_id,
        "application_id": item.application_id,
        "decision": item.decision,
        "selection_rank": item.selection_rank,
        "candidate_rank": item.candidate_rank,
        "backup_created_at": _iso(item.backup_created_at),
        "verification_status_at_planning": item.verification_status_at_planning,
        "last_verification_at_planning": _iso(item.last_verification_at_planning),
        "prediction_id": item.prediction_id,
        "prediction_status": item.prediction_status,
        "prediction_model_version": item.prediction_model_version,
        "predicted_at": _iso(item.predicted_at),
        "failure_probability": item.failure_probability,
        "uncertainty_score": item.uncertainty_score,
        "input_quality_flags": _loads(item.input_quality_flags, []),
        "criticality_label": item.criticality_label,
        "application_criticality": item.application_criticality,
        "dependency_indicator": item.dependency_indicator,
        "urgency_score": item.urgency_score,
        "overdue": item.overdue,
        "rule_findings": _loads(item.rule_findings, []),
        "estimated_cost_seconds": item.estimated_cost_seconds,
        "cost_estimation_method": item.cost_estimation_method,
        "cost_sample_count": item.cost_sample_count,
        "cost_quality_flags": _loads(item.cost_quality_flags, []),
        "risk_component": item.risk_component,
        "uncertainty_component": item.uncertainty_component,
        "dependency_component": item.dependency_component,
        "urgency_component": item.urgency_component,
        "utility_score": item.utility_score,
        "priority_score": item.priority_score,
        "decision_reasons": _loads(item.decision_reasons, []),
        "explanation": _loads(item.explanation, {}),
        "execution_status": item.execution_status,
        "reservation_active": item.reservation_active,
        "verification_id": item.verification_id,
        "verification_outcome": item.verification_outcome,
        "actual_cost_seconds": item.actual_cost_seconds,
        "dispatched_at": _iso(item.dispatched_at),
        "finished_at": _iso(item.finished_at),
        "execution_detail": item.execution_detail,
    }


def list_plans(
    session: Session, *, status: str | None = None, limit: int = 50
) -> list[dict[str, Any]]:
    if status is not None and status not in PLAN_STATUSES:
        raise ValueError(f"status must be one of {list(PLAN_STATUSES)}")
    query = select(VerificationPlan)
    if status:
        query = query.where(VerificationPlan.status == status)
    query = query.order_by(VerificationPlan.created_at.desc(),
                           VerificationPlan.plan_id.desc()).limit(limit)
    return [plan_to_dict(plan) for plan in session.execute(query).scalars()]


def report(session: Session, plan: VerificationPlan) -> dict[str, Any]:
    """Planned versus actual, per item and in total, stated plainly."""
    items = execution.plan_items(session, plan.plan_id)
    selected = [i for i in items if i.decision == DECISION_SELECTED]
    rows = []
    for item in selected:
        error = None
        if item.actual_cost_seconds is not None and item.estimated_cost_seconds is not None:
            error = round(item.actual_cost_seconds - item.estimated_cost_seconds, 3)
        rows.append(
            {
                "selection_rank": item.selection_rank,
                "backup_id": item.backup_id,
                "execution_status": item.execution_status,
                "verification_id": item.verification_id,
                "verification_outcome": item.verification_outcome,
                "estimated_cost_seconds": item.estimated_cost_seconds,
                "actual_cost_seconds": item.actual_cost_seconds,
                "estimate_error_seconds": error,
                "execution_detail": item.execution_detail,
            }
        )
    deferred_reasons: dict[str, int] = {}
    for item in items:
        if item.decision == DECISION_DEFERRED:
            for reason in _loads(item.decision_reasons, []):
                deferred_reasons[reason] = deferred_reasons.get(reason, 0) + 1
    excluded_reasons: dict[str, int] = {}
    for item in items:
        if item.decision == DECISION_EXCLUDED:
            for reason in _loads(item.decision_reasons, []):
                excluded_reasons[reason] = excluded_reasons.get(reason, 0) + 1
    return {
        "plan": plan_to_dict(plan),
        "budget": {
            "planning_budget_seconds": plan.budget_seconds,
            "estimated_selected_seconds": plan.estimated_total_cost_seconds,
            "estimated_remaining_seconds": plan.estimated_remaining_seconds,
            "actual_consumed_seconds": plan.actual_consumed_seconds,
            "remaining_execution_seconds": execution.remaining_execution_budget(plan),
            "budget_overrun_seconds": plan.budget_overrun_seconds,
            "overrun_occurred": plan.budget_overrun_seconds > 0,
            "per_verification_hard_timeout_seconds": (
                get_settings().verification_timeout_seconds
            ),
            "enforcement_note": (
                "Selection never exceeds the planning budget in estimated seconds. During "
                "execution a new verification starts only if its estimate fits the "
                "remaining budget, but a running verification is never stopped to honour "
                "an estimate; only the per-verification timeout is a hard limit. Actual "
                "consumption can therefore exceed the budget, and any overrun is shown "
                "here."
            ),
        },
        "outcomes": {
            "completed": plan.completed_count,
            "passed": plan.passed_count,
            "failed": plan.failed_count,
            "inconclusive": plan.inconclusive_count,
            "skipped": plan.skipped_count,
        },
        "items": rows,
        "deferred_reason_counts": deferred_reasons,
        "excluded_reason_counts": excluded_reasons,
        "notes": [
            SELECTED_DISCLAIMER,
            DEFERRED_DISCLAIMER,
            "Inconclusive means the lab could not produce an answer; it is not a "
            "failed backup.",
            "Sandbox verification time is not a production recovery time objective.",
            (
                "This plan was ranked by a model-based strategy."
                if plan.actual_strategy in ML_STRATEGIES
                else "This plan was ranked without any model; it is not AI-generated."
            ),
        ],
    }


# ---------------------------------------------------------------------------
# Candidates
# ---------------------------------------------------------------------------


def candidate_to_dict(record: CandidateRecord) -> dict[str, Any]:
    prediction = record.prediction or {}
    return {
        "backup_id": record.backup_id,
        "application_id": record.application_id,
        "application_name": record.application_name,
        "backup_created_at": _iso(record.backup_created_at),
        "verification_status": record.verification_status,
        "last_verification_at": _iso(record.last_verification_at),
        "eligible": record.eligible,
        "eligibility_reasons": record.eligibility_reasons,
        "exclusion_reasons": record.exclusion_reasons,
        "research": record.research,
        "criticality_label": record.criticality_label,
        "application_criticality": record.criticality,
        "dependency_indicator": record.dependency_indicator,
        "urgency_score": record.urgency.urgency if record.urgency else None,
        "overdue": bool(record.urgency and record.urgency.overdue),
        "rule_findings": list(record.rule_findings),
        "estimated_cost_seconds": (
            record.cost.estimated_duration_seconds if record.cost else None
        ),
        "cost_estimation_method": record.cost.estimation_method if record.cost else None,
        "cost_sample_count": (
            record.cost.relevant_historical_sample_count if record.cost else None
        ),
        "cost_quality_flags": list(record.cost.cost_quality_flags) if record.cost else [],
        "prediction_status": prediction.get("status") if prediction else None,
        "failure_probability": prediction.get("failure_probability"),
        "uncertainty_score": prediction.get("uncertainty_score"),
        "input_quality_flags": prediction.get("input_quality_flags") or [],
        "prediction_model_version": prediction.get("model_version"),
        "predicted_at": _iso(prediction.get("predicted_at")),
    }


def candidates(session: Session, policy: EffectivePolicy) -> dict[str, Any]:
    pool, model = planning.preview_candidates(session, policy)
    return {
        "as_of": pool.as_of.isoformat(),
        "policy_id": policy.policy_id,
        "eligible_count": len(pool.eligible),
        "excluded_count": len(pool.excluded),
        "out_of_scope_count": pool.out_of_scope_count,
        "incomplete_backup_count": pool.incomplete_backup_count,
        "model_available": model.available,
        "model_version": model.model_version,
        "model_unavailable_reason": model.reason,
        "eligible": [candidate_to_dict(r) for r in pool.eligible],
        "excluded": [candidate_to_dict(r) for r in pool.excluded],
        "note": (
            "Read-only preview. Stored fresh predictions are shown; none are generated "
            "until a plan is requested."
        ),
    }


# ---------------------------------------------------------------------------
# Status and evaluations
# ---------------------------------------------------------------------------


def status(session: Session) -> dict[str, Any]:
    settings = get_settings()
    model = planning.resolve_model(session)
    pool, _model = planning.preview_candidates(session, defaults())
    plan_counts = dict(
        session.execute(
            select(VerificationPlan.status, func.count()).group_by(VerificationPlan.status)
        ).all()
    )
    policy_count = session.execute(
        select(func.count()).select_from(VerificationPolicy)
    ).scalar_one()
    enabled = session.execute(
        select(func.count()).select_from(VerificationPolicy).where(
            VerificationPolicy.enabled.is_(True)
        )
    ).scalar_one()
    return {
        "verification_scheduler_enabled": settings.verification_scheduler_enabled,
        "automatic_execution_allowed": settings.scheduling_automatic_execution_allowed,
        "model_status": "AVAILABLE" if model.available else "MODEL_UNAVAILABLE",
        "model_id": model.model.model_id if model.model else None,
        "model_version": model.model_version,
        "model_unavailable_reason": model.reason,
        "default_eligible_candidate_count": len(pool.eligible),
        "policy_count": policy_count,
        "enabled_policy_count": enabled,
        "plans_by_status": plan_counts,
        "strategies": describe_strategies(),
        "strategy_names": list(SCHEDULING_STRATEGIES),
        "verification_timeout_seconds": settings.verification_timeout_seconds,
        "limits": {
            "max_budget_seconds": settings.scheduling_max_budget_seconds,
            "max_tests_per_plan": settings.scheduling_max_tests_per_plan,
            "max_candidates": settings.scheduling_max_candidates,
        },
    }


def evaluations_root() -> Path:
    return Path(get_settings().research_data_dir) / "scheduling_evaluations"


def list_evaluations(limit: int = 50) -> dict[str, Any]:
    """Saved offline evaluation reports. Empty until one is actually run."""
    root = evaluations_root()
    entries: list[dict[str, Any]] = []
    if root.is_dir():
        for directory in sorted(root.iterdir(), reverse=True):
            report_path = directory / "report.json"
            if not directory.is_dir() or not report_path.is_file():
                continue
            document = _loads(report_path.read_text(encoding="utf-8"), {})
            entries.append(
                {
                    "evaluation_id": document.get("evaluation_id", directory.name),
                    "created_at": document.get("created_at"),
                    "dataset_version": document.get("dataset_version"),
                    "split": document.get("split"),
                    "model_id": (document.get("model") or {}).get("model_id"),
                    "results_are_research_evidence": document.get(
                        "results_are_research_evidence", False
                    ),
                    "evidence_note": document.get("evidence_note"),
                    "summary": document.get("summary", []),
                }
            )
            if len(entries) >= limit:
                break
    return {
        "evaluations": entries,
        "count": len(entries),
        "empty_state_message": None
        if entries
        else (
            "No scheduling evaluation has been run. Evaluations need a real research "
            "dataset and a research-trained model; see docs/SCHEDULING.md."
        ),
    }


__all__ = [
    "candidate_to_dict",
    "candidates",
    "item_to_dict",
    "list_evaluations",
    "list_plans",
    "plan_detail",
    "plan_to_dict",
    "report",
    "resolve_policy",
    "status",
]
