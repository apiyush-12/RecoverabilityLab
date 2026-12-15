"""Pydantic schemas for verification policies and plans.

Every limit is bounded here as well as in the policy validator, so an
out-of-range request is refused at the edge with a 422. Nothing accepts a
filesystem path, a model artifact or a URL.

Prediction fields are optional throughout: when no model informed a
decision they are null, never a placeholder.
"""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

Strategy = Literal[
    "RANDOM", "NEWEST_FIRST", "PERIODIC", "RULE_BASED", "RISK_ONLY", "UNCERTAINTY_AWARE"
]
FallbackStrategy = Literal["RULE_BASED", "PERIODIC", "NEWEST_FIRST", "RANDOM"]
SelectionMethod = Literal["GREEDY", "KNAPSACK"]
ExecutionMode = Literal["MANUAL_APPROVAL", "AUTOMATIC"]
ApplicationId = Field(min_length=1, max_length=64)

_WEIGHT = dict(ge=0.0, le=10.0, allow_inf_nan=False)


class _PolicyFields(BaseModel):
    model_config = ConfigDict(extra="forbid")

    application_scope: list[str] | None = Field(default=None, max_length=200)
    scheduling_strategy: Strategy | None = None
    fallback_strategy: FallbackStrategy | None = None
    selection_method: SelectionMethod | None = None
    execution_mode: ExecutionMode | None = None
    schedule_interval_minutes: int | None = Field(default=None, ge=15, le=10_080)
    verification_budget_seconds: int | None = Field(default=None, ge=60, le=86_400)
    maximum_tests_per_plan: int | None = Field(default=None, ge=1, le=50)
    maximum_candidate_count: int | None = Field(default=None, ge=1, le=500)
    minimum_estimated_test_cost_seconds: int | None = Field(default=None, ge=1, le=7_200)
    prediction_max_age_minutes: int | None = Field(default=None, ge=1, le=10_080)
    verified_backup_retest_interval_hours: int | None = Field(default=None, ge=1, le=8_760)
    failed_backup_retest_interval_hours: int | None = Field(default=None, ge=1, le=8_760)
    inconclusive_retest_interval_hours: int | None = Field(default=None, ge=1, le=8_760)
    maximum_deferral_hours: int | None = Field(default=None, ge=1, le=8_760)
    include_research_backups: bool | None = None
    risk_weight: float | None = Field(default=None, **_WEIGHT)
    uncertainty_weight: float | None = Field(default=None, **_WEIGHT)
    dependency_weight: float | None = Field(default=None, **_WEIGHT)
    urgency_weight: float | None = Field(default=None, **_WEIGHT)
    random_seed: int | None = Field(default=None, ge=0, le=2**31 - 1)


class VerificationPolicyCreate(_PolicyFields):
    name: str = Field(min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=2000)
    enabled: bool = False


class VerificationPolicyUpdate(_PolicyFields):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=2000)
    enabled: bool | None = None


class VerificationPolicyOut(BaseModel):
    policy_id: str
    name: str
    description: str | None = None
    enabled: bool
    application_scope: list[str] | None = None
    scheduling_strategy: str
    fallback_strategy: str
    selection_method: str
    execution_mode: str
    schedule_interval_minutes: int
    verification_budget_seconds: int
    maximum_tests_per_plan: int
    maximum_candidate_count: int
    minimum_estimated_test_cost_seconds: int
    prediction_max_age_minutes: int
    verified_backup_retest_interval_hours: int
    failed_backup_retest_interval_hours: int
    inconclusive_retest_interval_hours: int
    maximum_deferral_hours: int
    include_research_backups: bool
    risk_weight: float
    uncertainty_weight: float
    dependency_weight: float
    urgency_weight: float
    random_seed: int
    weights_normalised: dict[str, float]
    automatic_execution_effective: bool = Field(
        description="True only when the policy is AUTOMATIC and the deployment allows "
        "automatic execution; otherwise generated plans wait for approval."
    )
    last_scheduled_at: str | None = None
    created_at: str | None = None
    updated_at: str | None = None


class PlanCreateRequest(BaseModel):
    """Generate a DRAFT plan from a policy (or development defaults) plus overrides."""

    model_config = ConfigDict(extra="forbid")

    policy_id: str | None = Field(default=None, min_length=1, max_length=64)
    application_scope: list[str] | None = Field(default=None, max_length=200)
    scheduling_strategy: Strategy | None = None
    fallback_strategy: FallbackStrategy | None = None
    selection_method: SelectionMethod | None = None
    verification_budget_seconds: int | None = Field(default=None, ge=60, le=86_400)
    maximum_tests_per_plan: int | None = Field(default=None, ge=1, le=50)
    maximum_candidate_count: int | None = Field(default=None, ge=1, le=500)
    risk_weight: float | None = Field(default=None, **_WEIGHT)
    uncertainty_weight: float | None = Field(default=None, **_WEIGHT)
    dependency_weight: float | None = Field(default=None, **_WEIGHT)
    urgency_weight: float | None = Field(default=None, **_WEIGHT)
    random_seed: int | None = Field(default=None, ge=0, le=2**31 - 1)

    def overrides(self) -> dict[str, Any]:
        return {
            key: value
            for key, value in self.model_dump(exclude={"policy_id"}).items()
            if value is not None
        }


class PlanCancelRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str | None = Field(default=None, max_length=500)


class PlanOut(BaseModel):
    model_config = ConfigDict(protected_namespaces=())

    plan_id: str
    policy_id: str | None = None
    trigger_type: str
    requested_strategy: str
    actual_strategy: str
    ai_assisted: bool = Field(
        description="True only when a model-based strategy actually ranked the plan."
    )
    fallback_used: bool
    fallback_reason: str | None = None
    model_status: str
    model_id: str | None = None
    model_version: str | None = None
    feature_schema_version: str | None = None
    selection_method: str
    random_seed: int | None = None
    execution_mode: str
    application_scope: list[str] | None = None
    configuration_version: str
    scheduler_version: str
    budget_seconds: int
    maximum_tests: int
    estimated_used_seconds: float
    estimated_remaining_seconds: float
    actual_consumed_seconds: float
    remaining_execution_seconds: float
    budget_overrun_seconds: float
    candidate_count: int
    eligible_count: int
    selected_count: int
    deferred_count: int
    excluded_count: int
    completed_count: int
    passed_count: int
    failed_count: int
    inconclusive_count: int
    skipped_count: int
    status: str
    status_detail: str | None = None
    error_message: str | None = None
    created_at: str | None = None
    approved_at: str | None = None
    started_at: str | None = None
    completed_at: str | None = None
    cancelled_at: str | None = None


class PlanDetailOut(PlanOut):
    configuration_snapshot: dict[str, Any] = Field(default_factory=dict)


class PlanItemOut(BaseModel):
    item_id: int
    plan_id: str
    backup_id: str
    application_id: str
    decision: str
    selection_rank: int | None = None
    candidate_rank: int | None = None
    backup_created_at: str | None = None
    verification_status_at_planning: str | None = None
    last_verification_at_planning: str | None = None
    prediction_id: str | None = None
    prediction_status: str | None = None
    prediction_model_version: str | None = None
    predicted_at: str | None = None
    failure_probability: float | None = None
    uncertainty_score: float | None = None
    input_quality_flags: list[str] = Field(default_factory=list)
    criticality_label: str | None = None
    application_criticality: float | None = None
    dependency_indicator: float | None = None
    urgency_score: float | None = None
    overdue: bool = False
    rule_findings: list[str] = Field(default_factory=list)
    estimated_cost_seconds: float | None = None
    cost_estimation_method: str | None = None
    cost_sample_count: int | None = None
    cost_quality_flags: list[str] = Field(default_factory=list)
    risk_component: float | None = None
    uncertainty_component: float | None = None
    dependency_component: float | None = None
    urgency_component: float | None = None
    utility_score: float | None = None
    priority_score: float | None = None
    decision_reasons: list[str] = Field(default_factory=list)
    explanation: dict[str, Any] = Field(default_factory=dict)
    execution_status: str
    reservation_active: bool
    verification_id: str | None = None
    verification_outcome: str | None = None
    actual_cost_seconds: float | None = None
    dispatched_at: str | None = None
    finished_at: str | None = None
    execution_detail: str | None = None


class PlanItemListOut(BaseModel):
    plan_id: str
    items: list[PlanItemOut]
    count: int


class PlanReportOut(BaseModel):
    plan: PlanOut
    budget: dict[str, Any]
    outcomes: dict[str, int]
    items: list[dict[str, Any]]
    deferred_reason_counts: dict[str, int]
    excluded_reason_counts: dict[str, int]
    notes: list[str]


class CandidateOut(BaseModel):
    backup_id: str
    application_id: str
    application_name: str | None = None
    backup_created_at: str | None = None
    verification_status: str
    last_verification_at: str | None = None
    eligible: bool
    eligibility_reasons: list[str] = Field(default_factory=list)
    exclusion_reasons: list[str] = Field(default_factory=list)
    research: bool
    criticality_label: str | None = None
    application_criticality: float | None = None
    dependency_indicator: float | None = None
    urgency_score: float | None = None
    overdue: bool = False
    rule_findings: list[str] = Field(default_factory=list)
    estimated_cost_seconds: float | None = None
    cost_estimation_method: str | None = None
    cost_sample_count: int | None = None
    cost_quality_flags: list[str] = Field(default_factory=list)
    prediction_status: str | None = None
    failure_probability: float | None = None
    uncertainty_score: float | None = None
    input_quality_flags: list[str] = Field(default_factory=list)
    prediction_model_version: str | None = None
    predicted_at: str | None = None


class CandidatesOut(BaseModel):
    model_config = ConfigDict(protected_namespaces=())

    as_of: str
    policy_id: str | None = None
    eligible_count: int
    excluded_count: int
    out_of_scope_count: int
    incomplete_backup_count: int
    model_available: bool
    model_version: str | None = None
    model_unavailable_reason: str | None = None
    eligible: list[CandidateOut]
    excluded: list[CandidateOut]
    note: str


class SchedulingStatusOut(BaseModel):
    model_config = ConfigDict(protected_namespaces=())

    verification_scheduler_enabled: bool
    automatic_execution_allowed: bool
    model_status: str
    model_id: str | None = None
    model_version: str | None = None
    model_unavailable_reason: str | None = None
    default_eligible_candidate_count: int
    policy_count: int
    enabled_policy_count: int
    plans_by_status: dict[str, int]
    strategies: list[dict[str, Any]]
    strategy_names: list[str]
    verification_timeout_seconds: int
    limits: dict[str, int]


class EvaluationListOut(BaseModel):
    evaluations: list[dict[str, Any]]
    count: int
    empty_state_message: str | None = None


__all__ = [
    "CandidatesOut",
    "EvaluationListOut",
    "PlanCancelRequest",
    "PlanCreateRequest",
    "PlanDetailOut",
    "PlanItemListOut",
    "PlanOut",
    "PlanReportOut",
    "SchedulingStatusOut",
    "VerificationPolicyCreate",
    "VerificationPolicyOut",
    "VerificationPolicyUpdate",
]
