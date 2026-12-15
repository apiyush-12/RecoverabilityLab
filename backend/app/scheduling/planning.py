"""Budget-constrained verification plan generation.

One call produces one DRAFT plan from one consistent candidate snapshot:

1. discover candidates and record why each excluded backup was excluded;
2. resolve the operational model; fall back explicitly when there is none;
3. retrieve fresh predictions or generate them through the Phase 5
   inference service, using that one model for the whole plan;
4. estimate each candidate's verification cost from prior history only;
5. rank and select under the budget and test limit;
6. persist the plan, every item, its inputs and its explanation.

Nothing here dispatches a verification, changes a backup, trains a model or
activates one. A draft is a preview; approval reserves its selections.
"""
from __future__ import annotations

import json
import logging
import statistics
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.ml import inference, registry
from app.ml.inference import NO_MODEL_MESSAGE
from app.models import Backup, MLModel, MLPrediction, VerificationPlan, VerificationPlanItem
from app.models.enums import (
    DECISION_EXCLUDED,
    DECISION_SELECTED,
    ITEM_NOT_SCHEDULED,
    ML_STRATEGIES,
    MODEL_ORIGIN_RESEARCH,
    PLAN_DRAFT,
    PLAN_MODEL_AVAILABLE,
    PLAN_MODEL_NO_PREDICTIONS,
    PLAN_MODEL_NOT_REQUIRED,
    PLAN_MODEL_UNAVAILABLE,
    PREDICTION_AVAILABLE,
    STRATEGY_RANDOM,
    STRATEGY_RULE_BASED,
    VERIFICATION_PLAN_ID_PREFIX,
)
from app.research.schema import FEATURE_SCHEMA_VERSION
from app.scheduling import candidates as candidate_discovery
from app.scheduling.algorithms import SchedulingCandidate, SelectionResult, run_strategy
from app.scheduling.candidates import CandidatePool, CandidateRecord
from app.scheduling.cost_estimation import load_history
from app.scheduling.explanations import explain
from app.scheduling.policy import SCHEDULER_VERSION, EffectivePolicy, validate
from app.scheduling.scoring import UNFAMILIAR_INPUT_FLAGS

logger = logging.getLogger("control_plane.scheduling.planning")

PREDICTION_NOT_GENERATED = "NOT_GENERATED_BATCH_LIMIT"


class PlanningError(RuntimeError):
    """Raised when a plan cannot be generated."""


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


def _json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, default=str)


# ---------------------------------------------------------------------------
# Model and predictions
# ---------------------------------------------------------------------------


@dataclass
class ModelResolution:
    model: MLModel | None
    reason: str | None

    @property
    def available(self) -> bool:
        return self.model is not None

    @property
    def model_version(self) -> str | None:
        if self.model is None:
            return None
        return f"{self.model.model_name}-{self.model.model_version}"


def resolve_model(session: Session) -> ModelResolution:
    """The one model a plan may use, or the reason there is none.

    A FIXTURE model is refused here even though activation already refuses
    one, because a scheduler acting on a test-only model would be making
    operational decisions from invented labels.
    """
    settings = get_settings()
    if not settings.ml_enabled:
        return ModelResolution(None, "risk prediction is disabled (ML_ENABLED is false)")
    active = registry.active_model(session)
    if active is None:
        return ModelResolution(None, NO_MODEL_MESSAGE)
    if active.origin != MODEL_ORIGIN_RESEARCH:
        return ModelResolution(
            None, f"the active model {active.model_id} is not research-trained; test-only "
            "models are never used for scheduling",
        )
    if active.feature_schema_version != FEATURE_SCHEMA_VERSION:
        return ModelResolution(
            None, f"the active model {active.model_id} uses feature schema "
            f"{active.feature_schema_version}, this build produces {FEATURE_SCHEMA_VERSION}",
        )
    return ModelResolution(active, None)


def _prediction_info(record: MLPrediction | inference.PredictionResult, source: str) -> dict:
    if isinstance(record, MLPrediction):
        flags = json.loads(record.input_quality_flags or "[]")
        return {
            "prediction_id": record.prediction_id,
            "status": record.prediction_status,
            "status_detail": record.status_detail,
            "failure_probability": record.failure_probability,
            "uncertainty_score": record.uncertainty_score,
            "input_quality_flags": flags,
            "model_id": record.model_id,
            "model_version": record.model_version,
            "feature_schema_version": record.feature_schema_version,
            "predicted_at": _aware(record.predicted_at),
            "source": source,
        }
    return {
        "prediction_id": record.prediction_id,
        "status": record.status,
        "status_detail": record.status_detail,
        "failure_probability": record.failure_probability,
        "uncertainty_score": record.uncertainty_score,
        "input_quality_flags": list(record.input_quality_flags),
        "model_id": record.model_id,
        "model_version": record.model_version,
        "feature_schema_version": record.feature_schema_version,
        "predicted_at": _aware(record.predicted_at),
        "source": source,
    }


def fresh_prediction(
    session: Session, backup_id: str, model: MLModel, *, now: datetime, max_age_minutes: int
) -> MLPrediction | None:
    """The newest AVAILABLE prediction by *this* model, within the freshness window.

    Predictions from any other model, under any other feature schema, or
    older than ``prediction_max_age_minutes`` are ignored, so one plan
    never mixes models and never acts on a stale estimate.
    """
    cutoff = now - timedelta(minutes=max_age_minutes)
    return session.execute(
        select(MLPrediction)
        .where(
            MLPrediction.backup_id == backup_id,
            MLPrediction.model_id == model.model_id,
            MLPrediction.prediction_status == PREDICTION_AVAILABLE,
            MLPrediction.feature_schema_version == model.feature_schema_version,
            MLPrediction.predicted_at >= cutoff,
        )
        .order_by(MLPrediction.predicted_at.desc(), MLPrediction.prediction_id.desc())
        .limit(1)
    ).scalar_one_or_none()


def gather_predictions(
    session: Session,
    model: MLModel,
    records: list[CandidateRecord],
    *,
    now: datetime,
    max_age_minutes: int,
    generate: bool = True,
) -> None:
    """Attach a prediction to each record, reusing fresh ones where possible.

    Generation goes through the Phase 5 inference service with the resolved
    model pinned, which persists a normal prediction row and nothing else.
    When the service cannot predict, its actual unavailable status is kept.
    """
    budget = get_settings().ml_max_batch_size
    generated = 0
    for record in records:
        stored = fresh_prediction(
            session, record.backup_id, model, now=now, max_age_minutes=max_age_minutes
        )
        if stored is not None:
            record.prediction = _prediction_info(stored, "STORED")
            continue
        if not generate:
            record.prediction = None
            continue
        if generated >= budget:
            record.prediction = {
                "prediction_id": None,
                "status": PREDICTION_NOT_GENERATED,
                "status_detail": f"inference batch limit of {budget} reached for this plan",
                "failure_probability": None,
                "uncertainty_score": None,
                "input_quality_flags": [],
                "model_id": model.model_id,
                "model_version": model.model_version,
                "feature_schema_version": model.feature_schema_version,
                "predicted_at": None,
                "source": "NOT_GENERATED",
            }
            continue
        backup = session.get(Backup, record.backup_id)
        if backup is None:  # pragma: no cover - discovered in the same session
            continue
        result = inference.predict_backup(session, backup, model=model)
        generated += 1
        record.prediction = _prediction_info(result, "GENERATED")


def _available(record: CandidateRecord) -> bool:
    prediction = record.prediction or {}
    return (
        prediction.get("status") == PREDICTION_AVAILABLE
        and prediction.get("failure_probability") is not None
    )


def to_candidate(record: CandidateRecord, *, use_predictions: bool) -> SchedulingCandidate:
    prediction = record.prediction or {}
    available = use_predictions and _available(record)
    flags = set(prediction.get("input_quality_flags") or [])
    if record.cost is None or record.urgency is None:
        raise PlanningError(f"candidate {record.backup_id} is missing planning inputs")
    return SchedulingCandidate(
        candidate_id=record.backup_id,
        application_id=record.application_id,
        estimated_cost_seconds=record.cost.estimated_duration_seconds,
        age_hours=record.age_hours,
        staleness_hours=record.staleness_hours,
        never_verified=record.last_verification_at is None,
        failure_probability=prediction.get("failure_probability") if available else None,
        uncertainty_score=prediction.get("uncertainty_score") if available else None,
        prediction_available=available,
        unfamiliar_input=bool(available and flags & UNFAMILIAR_INPUT_FLAGS),
        criticality=record.criticality,
        dependency_indicator=record.dependency_indicator,
        urgency=record.urgency.urgency,
        overdue=record.urgency.overdue,
        rule_findings=record.rule_findings,
    )


# ---------------------------------------------------------------------------
# Plan generation
# ---------------------------------------------------------------------------


@dataclass
class PlanDraft:
    """The computed plan before persistence; also used by previews and tests."""

    policy: EffectivePolicy
    pool: CandidatePool
    requested_strategy: str
    actual_strategy: str
    model_status: str
    fallback_reason: str | None
    model: ModelResolution
    result: SelectionResult
    notes: list[str] = field(default_factory=list)
    # Wall time of discovery, prediction lookup or generation, costing and
    # selection; includes any inference the plan triggered.
    planning_duration_ms: float | None = None


def compute(
    session: Session,
    policy: EffectivePolicy,
    *,
    now: datetime | None = None,
    generate_predictions: bool = True,
) -> PlanDraft:
    started = time.perf_counter()
    policy = validate(policy)
    now = _aware(now) or _utcnow()
    history = load_history(session, now)
    pool = candidate_discovery.discover(session, policy, now=now, history=history)

    requested = policy.scheduling_strategy
    actual = requested
    model = ModelResolution(None, None)
    model_status = PLAN_MODEL_NOT_REQUIRED
    fallback_reason: str | None = None
    notes: list[str] = []

    if requested in ML_STRATEGIES:
        model = resolve_model(session)
        if not model.available:
            actual = policy.fallback_strategy
            model_status = PLAN_MODEL_UNAVAILABLE
            fallback_reason = f"MODEL_UNAVAILABLE: {model.reason}"
        else:
            model_status = PLAN_MODEL_AVAILABLE
            if pool.eligible:
                gather_predictions(
                    session,
                    model.model,
                    pool.eligible,
                    now=now,
                    max_age_minutes=policy.prediction_max_age_minutes,
                    generate=generate_predictions,
                )
                scored = sum(1 for r in pool.eligible if _available(r))
                if scored == 0:
                    actual = policy.fallback_strategy
                    model_status = PLAN_MODEL_NO_PREDICTIONS
                    fallback_reason = (
                        "NO_PREDICTIONS_AVAILABLE: the active model produced no usable "
                        "prediction for any eligible candidate"
                    )
                elif scored < len(pool.eligible):
                    notes.append(
                        f"{len(pool.eligible) - scored} of {len(pool.eligible)} candidates had "
                        "no usable prediction and were handled by the documented "
                        "unscored-candidate policy"
                    )

    use_predictions = actual in ML_STRATEGIES
    scheduling_candidates = [to_candidate(r, use_predictions=use_predictions)
                             for r in pool.eligible]
    result = run_strategy(
        actual,
        scheduling_candidates,
        budget_seconds=float(policy.verification_budget_seconds),
        maximum_tests=policy.maximum_tests_per_plan,
        weights=policy.weights,
        seed=policy.random_seed,
        selection_method=policy.selection_method,
        overdue_first=True,
    )
    notes.extend(result.notes)
    return PlanDraft(
        policy=policy,
        pool=pool,
        requested_strategy=requested,
        actual_strategy=actual,
        model_status=model_status,
        fallback_reason=fallback_reason,
        model=model,
        result=result,
        notes=notes,
        planning_duration_ms=round((time.perf_counter() - started) * 1000, 2),
    )


def _next_plan_id(session: Session) -> str:
    count = session.execute(select(func.count()).select_from(VerificationPlan)).scalar_one()
    return f"{VERIFICATION_PLAN_ID_PREFIX}{count + 1:04d}"


def _item_inputs(record: CandidateRecord, *, use_predictions: bool) -> dict[str, Any]:
    prediction = record.prediction or {}
    available = use_predictions and _available(record)
    flags = list(prediction.get("input_quality_flags") or [])
    return {
        "failure_probability": prediction.get("failure_probability") if available else None,
        "uncertainty_score": prediction.get("uncertainty_score") if available else None,
        "prediction_status": prediction.get("status"),
        "unfamiliar_input": bool(available and set(flags) & UNFAMILIAR_INPUT_FLAGS),
        "application_criticality": record.criticality,
        "criticality_label": record.criticality_label,
        "dependency_indicator": record.dependency_indicator,
        "estimated_cost_seconds": record.cost.estimated_duration_seconds if record.cost else None,
        "overdue": bool(record.urgency and record.urgency.overdue),
        "rule_findings": list(record.rule_findings),
    }


def persist(
    session: Session,
    draft: PlanDraft,
    *,
    trigger_type: str = "MANUAL",
) -> VerificationPlan:
    policy = draft.policy
    result = draft.result
    pool = draft.pool
    use_predictions = draft.actual_strategy in ML_STRATEGIES
    costs = [r.cost.estimated_duration_seconds for r in pool.eligible if r.cost]
    median_cost = statistics.median(costs) if costs else None
    selected = [d for d in result.decisions if d.decision == DECISION_SELECTED]

    snapshot = policy.snapshot()
    snapshot.update(
        {
            "requested_strategy": draft.requested_strategy,
            "actual_strategy": draft.actual_strategy,
            "fallback_reason": draft.fallback_reason,
            "model": {
                "status": draft.model_status,
                "model_id": draft.model.model.model_id if draft.model.model else None,
                "model_version": draft.model.model_version,
                "reason_unavailable": draft.model.reason,
            },
            "pool": {
                "as_of": pool.as_of.isoformat(),
                "eligible": len(pool.eligible),
                "excluded": len(pool.excluded),
                "out_of_scope": pool.out_of_scope_count,
                "incomplete_backups": pool.incomplete_backup_count,
                "median_estimated_cost_seconds": median_cost,
            },
            "selection": {
                "method": result.selection_method,
                "notes": draft.notes,
                "overdue_first": True,
                "planning_duration_ms": draft.planning_duration_ms,
            },
        }
    )

    for attempt in range(5):
        plan = VerificationPlan(
            plan_id=_next_plan_id(session),
            policy_id=policy.policy_id,
            trigger_type=trigger_type,
            requested_strategy=draft.requested_strategy,
            actual_strategy=draft.actual_strategy,
            fallback_reason=draft.fallback_reason,
            model_status=draft.model_status,
            model_id=draft.model.model.model_id if draft.model.model else None,
            model_version=draft.model.model_version,
            feature_schema_version=(
                draft.model.model.feature_schema_version if draft.model.model else None
            ),
            selection_method=result.selection_method,
            random_seed=policy.random_seed if draft.actual_strategy == STRATEGY_RANDOM else None,
            execution_mode=policy.execution_mode,
            application_scope=_json(policy.application_scope) if policy.application_scope else None,
            configuration_snapshot=_json(snapshot),
            configuration_version=policy.version(),
            scheduler_version=SCHEDULER_VERSION,
            budget_seconds=int(policy.verification_budget_seconds),
            maximum_tests=policy.maximum_tests_per_plan,
            estimated_total_cost_seconds=round(result.estimated_total_cost_seconds, 3),
            estimated_remaining_seconds=round(result.estimated_remaining_seconds, 3),
            candidate_count=pool.total,
            eligible_count=len(pool.eligible),
            selected_count=len(selected),
            deferred_count=len(result.decisions) - len(selected),
            excluded_count=len(pool.excluded),
            status=PLAN_DRAFT,
            status_detail="; ".join(draft.notes) or None,
            created_at=pool.as_of,
        )
        session.add(plan)
        try:
            session.flush()
        except IntegrityError:
            session.rollback()
            if attempt == 4:
                raise PlanningError("could not allocate a unique plan id") from None
            continue
        break

    by_id = {r.backup_id: r for r in pool.eligible}
    for decision in result.decisions:
        record = by_id[decision.candidate_id]
        inputs = _item_inputs(record, use_predictions=use_predictions)
        breakdown = decision.utility if use_predictions else None
        priority = None
        if use_predictions and decision.strategy_score is not None:
            priority = decision.strategy_score
        elif draft.actual_strategy == STRATEGY_RULE_BASED:
            priority = decision.strategy_score
        inputs["priority_score"] = priority
        explanation = explain(
            backup_id=record.backup_id,
            decision=decision.decision,
            actual_strategy=draft.actual_strategy,
            fallback_reason=draft.fallback_reason,
            inputs=inputs,
            selection_reasons=decision.reasons,
            eligibility_reasons=record.eligibility_reasons,
            exclusion_reasons=[],
            candidate_rank=decision.candidate_rank,
            pool_size=len(pool.eligible),
            pool_median_cost=median_cost,
            budget_seconds=float(policy.verification_budget_seconds),
        )
        session.add(_item(plan, record, inputs, decision.decision, explanation,
                          candidate_rank=decision.candidate_rank,
                          selection_rank=decision.selection_rank,
                          breakdown=breakdown, priority=priority,
                          reasons=[*record.eligibility_reasons, *decision.reasons]))

    for record in pool.excluded:
        inputs = _item_inputs(record, use_predictions=False)
        inputs["priority_score"] = None
        explanation = explain(
            backup_id=record.backup_id,
            decision=DECISION_EXCLUDED,
            actual_strategy=draft.actual_strategy,
            fallback_reason=None,
            inputs=inputs,
            selection_reasons=[],
            eligibility_reasons=[],
            exclusion_reasons=record.exclusion_reasons,
            candidate_rank=None,
            pool_size=len(pool.eligible),
            pool_median_cost=median_cost,
            budget_seconds=float(policy.verification_budget_seconds),
        )
        session.add(_item(plan, record, inputs, DECISION_EXCLUDED, explanation,
                          candidate_rank=None, selection_rank=None, breakdown=None,
                          priority=None, reasons=list(record.exclusion_reasons)))
    session.commit()
    session.refresh(plan)
    logger.info(
        "Verification plan generated",
        extra={
            "context": {
                "plan_id": plan.plan_id,
                "requested_strategy": plan.requested_strategy,
                "actual_strategy": plan.actual_strategy,
                "model_status": plan.model_status,
                "selected": plan.selected_count,
                "deferred": plan.deferred_count,
                "excluded": plan.excluded_count,
                "estimated_seconds": plan.estimated_total_cost_seconds,
                "budget_seconds": plan.budget_seconds,
            }
        },
    )
    return plan


def _item(
    plan: VerificationPlan,
    record: CandidateRecord,
    inputs: dict[str, Any],
    decision: str,
    explanation: dict[str, Any],
    *,
    candidate_rank: int | None,
    selection_rank: int | None,
    breakdown,
    priority: float | None,
    reasons: list[str],
) -> VerificationPlanItem:
    prediction = record.prediction or {}
    return VerificationPlanItem(
        plan_id=plan.plan_id,
        backup_id=record.backup_id,
        application_id=record.application_id,
        backup_created_at=record.backup_created_at,
        verification_status_at_planning=record.verification_status,
        last_verification_at_planning=record.last_verification_at,
        prediction_id=prediction.get("prediction_id"),
        prediction_status=prediction.get("status"),
        prediction_model_version=prediction.get("model_version"),
        predicted_at=prediction.get("predicted_at"),
        failure_probability=inputs["failure_probability"],
        uncertainty_score=inputs["uncertainty_score"],
        input_quality_flags=_json(prediction.get("input_quality_flags") or []),
        criticality_label=record.criticality_label,
        application_criticality=record.criticality,
        dependency_indicator=record.dependency_indicator,
        urgency_score=record.urgency.urgency if record.urgency else None,
        overdue=bool(record.urgency and record.urgency.overdue),
        rule_findings=_json(list(record.rule_findings)),
        estimated_cost_seconds=record.cost.estimated_duration_seconds if record.cost else None,
        cost_estimation_method=record.cost.estimation_method if record.cost else None,
        cost_sample_count=record.cost.relevant_historical_sample_count if record.cost else None,
        cost_quality_flags=_json(list(record.cost.cost_quality_flags) if record.cost else []),
        risk_component=breakdown.risk_component if breakdown else None,
        uncertainty_component=breakdown.uncertainty_component if breakdown else None,
        dependency_component=breakdown.dependency_component if breakdown else None,
        urgency_component=breakdown.urgency_component if breakdown else None,
        utility_score=breakdown.utility if breakdown else None,
        priority_score=priority,
        candidate_rank=candidate_rank,
        selection_rank=selection_rank,
        decision=decision,
        decision_reasons=_json(list(dict.fromkeys(reasons))),
        explanation=_json(explanation),
        execution_status=ITEM_NOT_SCHEDULED,
        reservation_active=False,
    )


def generate_plan(
    session: Session,
    policy: EffectivePolicy,
    *,
    trigger_type: str = "MANUAL",
    now: datetime | None = None,
) -> VerificationPlan:
    """Compute and persist a DRAFT plan."""
    draft = compute(session, policy, now=now)
    return persist(session, draft, trigger_type=trigger_type)


def preview_candidates(
    session: Session, policy: EffectivePolicy, *, now: datetime | None = None
) -> tuple[CandidatePool, ModelResolution]:
    """Read-only candidate view. Shows stored fresh predictions, generates none."""
    policy = validate(policy)
    now = _aware(now) or _utcnow()
    history = load_history(session, now)
    pool = candidate_discovery.discover(session, policy, now=now, history=history)
    model = resolve_model(session)
    if model.available and pool.eligible:
        gather_predictions(
            session, model.model, pool.eligible, now=now,
            max_age_minutes=policy.prediction_max_age_minutes, generate=False,
        )
    return pool, model


__all__ = [
    "ModelResolution",
    "PlanDraft",
    "PlanningError",
    "compute",
    "fresh_prediction",
    "gather_predictions",
    "generate_plan",
    "persist",
    "preview_candidates",
    "resolve_model",
    "to_candidate",
]
