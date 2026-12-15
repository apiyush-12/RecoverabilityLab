"""Verification policy and verification plan endpoints.

These follow the verification API's conventions: the console is a
loopback-only, single-operator tool, and a plan dispatches nothing that
``POST /backups/{id}/verify`` could not already dispatch. Plan generation
returns a DRAFT preview; approval reserves; execution returns 202 and the
verification-scheduler thread performs the work.

No endpoint here changes a backup's verification status. Only an executed
verification does that.
"""
from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, Path, Query, status
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.scheduling import execution, planning, service
from app.scheduling.algorithms import SelectionError
from app.scheduling.policy import (
    PolicyConflictError,
    PolicyError,
    PolicyNotFoundError,
    create_policy,
    get_policy,
    list_policies,
    policy_to_dict,
    update_policy,
    validate_scope_exists,
)
from app.scheduling.scoring import ScoringError
from app.schemas.scheduling import (
    CandidatesOut,
    EvaluationListOut,
    PlanCancelRequest,
    PlanCreateRequest,
    PlanDetailOut,
    PlanItemListOut,
    PlanOut,
    PlanReportOut,
    SchedulingStatusOut,
    VerificationPolicyCreate,
    VerificationPolicyOut,
    VerificationPolicyUpdate,
)

logger = logging.getLogger("control_plane.api.scheduling")

policy_router = APIRouter(prefix="/verification-policies", tags=["scheduling"])
router = APIRouter(prefix="/scheduling", tags=["scheduling"])

PlanId = Path(..., min_length=1, max_length=64)


def _plan_or_404(session: Session, plan_id: str):
    try:
        return execution.get_plan(session, plan_id)
    except execution.PlanNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc


# ---------------------------------------------------------------------------
# Policies
# ---------------------------------------------------------------------------


@policy_router.get("", response_model=list[VerificationPolicyOut])
def get_policies(session: Session = Depends(get_db)) -> list[VerificationPolicyOut]:
    return [VerificationPolicyOut.model_validate(policy_to_dict(p)) for p in list_policies(session)]


@policy_router.post("", response_model=VerificationPolicyOut, status_code=status.HTTP_201_CREATED)
def post_policy(
    payload: VerificationPolicyCreate, session: Session = Depends(get_db)
) -> VerificationPolicyOut:
    values = payload.model_dump(exclude={"name", "description", "enabled"}, exclude_none=True)
    try:
        record = create_policy(
            session,
            name=payload.name,
            description=payload.description,
            enabled=payload.enabled,
            values=values,
        )
    except PolicyConflictError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    except PolicyError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from exc
    return VerificationPolicyOut.model_validate(policy_to_dict(record))


@policy_router.get("/{policy_id}", response_model=VerificationPolicyOut)
def get_one_policy(
    policy_id: str = Path(..., min_length=1, max_length=64), session: Session = Depends(get_db)
) -> VerificationPolicyOut:
    try:
        record = get_policy(session, policy_id)
    except PolicyNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    return VerificationPolicyOut.model_validate(policy_to_dict(record))


@policy_router.patch("/{policy_id}", response_model=VerificationPolicyOut)
def patch_policy(
    payload: VerificationPolicyUpdate,
    policy_id: str = Path(..., min_length=1, max_length=64),
    session: Session = Depends(get_db),
) -> VerificationPolicyOut:
    """Edit a policy. Plans already generated from it keep their own snapshot."""
    try:
        record = get_policy(session, policy_id)
    except PolicyNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    changes = payload.model_dump(exclude_unset=True)
    try:
        record = update_policy(session, record, changes=changes)
    except PolicyConflictError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    except PolicyError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from exc
    return VerificationPolicyOut.model_validate(policy_to_dict(record))


# ---------------------------------------------------------------------------
# Status, candidates, evaluations
# ---------------------------------------------------------------------------


@router.get("/status", response_model=SchedulingStatusOut)
def get_status(session: Session = Depends(get_db)) -> SchedulingStatusOut:
    return SchedulingStatusOut.model_validate(service.status(session))


@router.get("/candidates", response_model=CandidatesOut)
def get_candidates(
    policy_id: str | None = Query(default=None, max_length=64),
    application_id: str | None = Query(default=None, max_length=64),
    session: Session = Depends(get_db),
) -> CandidatesOut:
    """Read-only candidate snapshot with eligibility and exclusion reasons."""
    overrides = {"application_scope": [application_id]} if application_id else None
    try:
        policy = service.resolve_policy(session, policy_id, overrides)
    except PolicyNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except PolicyError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from exc
    return CandidatesOut.model_validate(service.candidates(session, policy))


@router.get("/evaluations", response_model=EvaluationListOut)
def get_evaluations() -> EvaluationListOut:
    """Saved offline evaluation reports. Empty until a real evaluation runs."""
    return EvaluationListOut.model_validate(service.list_evaluations())


# ---------------------------------------------------------------------------
# Plans
# ---------------------------------------------------------------------------


@router.post("/plans", response_model=PlanDetailOut, status_code=status.HTTP_201_CREATED)
def post_plan(payload: PlanCreateRequest, session: Session = Depends(get_db)) -> PlanDetailOut:
    """Generate a DRAFT plan: a preview that reserves and dispatches nothing."""
    try:
        policy = service.resolve_policy(session, payload.policy_id, payload.overrides())
        validate_scope_exists(session, policy.application_scope)
        plan = planning.generate_plan(session, policy)
    except PolicyNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except (PolicyError, SelectionError, ScoringError) as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from exc
    except planning.PlanningError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    return PlanDetailOut.model_validate(service.plan_detail(plan))


@router.get("/plans", response_model=list[PlanOut])
def get_plans(
    plan_status: str | None = Query(default=None, alias="status", max_length=30),
    limit: int = Query(default=50, ge=1, le=200),
    session: Session = Depends(get_db),
) -> list[PlanOut]:
    try:
        plans = service.list_plans(session, status=plan_status, limit=limit)
    except ValueError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
    return [PlanOut.model_validate(p) for p in plans]


@router.get("/plans/{plan_id}", response_model=PlanDetailOut)
def get_plan(plan_id: str = PlanId, session: Session = Depends(get_db)) -> PlanDetailOut:
    return PlanDetailOut.model_validate(service.plan_detail(_plan_or_404(session, plan_id)))


@router.get("/plans/{plan_id}/items", response_model=PlanItemListOut)
def get_plan_items(
    plan_id: str = PlanId,
    decision: str | None = Query(default=None, pattern="^(SELECTED|DEFERRED|EXCLUDED)$"),
    session: Session = Depends(get_db),
) -> PlanItemListOut:
    plan = _plan_or_404(session, plan_id)
    items = [service.item_to_dict(i) for i in execution.plan_items(session, plan.plan_id,
                                                                    decision=decision)]
    return PlanItemListOut.model_validate({"plan_id": plan.plan_id, "items": items,
                                           "count": len(items)})


@router.post("/plans/{plan_id}/approve", response_model=PlanOut)
def approve(plan_id: str = PlanId, session: Session = Depends(get_db)) -> PlanOut:
    _plan_or_404(session, plan_id)
    try:
        plan = execution.approve_plan(session, plan_id)
    except execution.PlanStateError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    return PlanOut.model_validate(service.plan_to_dict(plan))


@router.post("/plans/{plan_id}/execute", response_model=PlanOut,
             status_code=status.HTTP_202_ACCEPTED)
def execute(plan_id: str = PlanId, session: Session = Depends(get_db)) -> PlanOut:
    """Start (or resume) execution. Returns at once; dispatch is asynchronous."""
    _plan_or_404(session, plan_id)
    try:
        plan = execution.start_execution(session, plan_id)
    except execution.PlanStateError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    return PlanOut.model_validate(service.plan_to_dict(plan))


@router.post("/plans/{plan_id}/cancel", response_model=PlanOut)
def cancel(
    payload: PlanCancelRequest | None = None,
    plan_id: str = PlanId,
    session: Session = Depends(get_db),
) -> PlanOut:
    _plan_or_404(session, plan_id)
    try:
        plan = execution.cancel_plan(session, plan_id, reason=payload.reason if payload else None)
    except execution.PlanStateError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    return PlanOut.model_validate(service.plan_to_dict(plan))


@router.get("/plans/{plan_id}/report", response_model=PlanReportOut)
def get_report(plan_id: str = PlanId, session: Session = Depends(get_db)) -> PlanReportOut:
    plan = _plan_or_404(session, plan_id)
    return PlanReportOut.model_validate(service.report(session, plan))


__all__ = ["policy_router", "router"]
