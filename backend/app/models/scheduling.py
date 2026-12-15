"""Phase 6 tables: verification policies, plans and plan items.

Three separations are encoded here.

A **verification policy is not a backup policy**. ``backup_policies``
decides when a backup is captured; ``verification_policies`` decides which
completed backups are restored and tested, under what budget. A scheduled
backup never implies a scheduled restore test.

A **plan is frozen when it is generated**. Every input that influenced a
decision (prediction, uncertainty, criticality, cost estimate, urgency, the
effective configuration) is copied onto the plan and its items. A later
model activation or policy edit cannot change what an existing plan says,
or why.

A **selected item is a reason to test, not evidence of failure**, and a
deferred item is not evidence of health. Neither touches a backup's
verification status; only an executed verification does that.
"""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base
from app.models.enums import (
    DECISION_EXCLUDED,
    EXECUTION_MANUAL_APPROVAL,
    ITEM_NOT_SCHEDULED,
    PLAN_DRAFT,
    PLAN_MODEL_NOT_REQUIRED,
    SELECTION_GREEDY,
    STRATEGY_RULE_BASED,
    STRATEGY_UNCERTAINTY_AWARE,
)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


STRATEGY_CHECK_VALUES = (
    "'RANDOM', 'NEWEST_FIRST', 'PERIODIC', 'RULE_BASED', 'RISK_ONLY', 'UNCERTAINTY_AWARE'"
)
FALLBACK_CHECK_VALUES = "'RULE_BASED', 'PERIODIC', 'NEWEST_FIRST', 'RANDOM'"
PLAN_STATUS_CHECK_VALUES = (
    "'DRAFT', 'APPROVED', 'RUNNING', 'COMPLETED', 'PARTIALLY_COMPLETED', "
    "'FAILED', 'CANCELLED', 'INTERRUPTED'"
)
ITEM_STATUS_CHECK_VALUES = (
    "'NOT_SCHEDULED', 'PENDING', 'DISPATCHED', 'COMPLETED', 'SKIPPED', 'CANCELLED'"
)
MODEL_STATUS_CHECK_VALUES = (
    "'AVAILABLE', 'MODEL_UNAVAILABLE', 'NO_PREDICTIONS_AVAILABLE', 'NOT_REQUIRED'"
)


class VerificationPolicy(Base):
    """How, how often and within what budget completed backups are tested.

    Automatic plan generation is off until ``enabled`` is set, and AUTOMATIC
    execution additionally requires the deployment-wide
    ``SCHEDULING_AUTOMATIC_EXECUTION_ALLOWED`` switch.
    """

    __tablename__ = "verification_policies"

    policy_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False, unique=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # JSON list of application ids. NULL means every registered application
    # that is not a research workload.
    application_scope: Mapped[str | None] = mapped_column(Text, nullable=True)

    scheduling_strategy: Mapped[str] = mapped_column(
        String(30), nullable=False, default=STRATEGY_UNCERTAINTY_AWARE
    )
    fallback_strategy: Mapped[str] = mapped_column(
        String(30), nullable=False, default=STRATEGY_RULE_BASED
    )
    selection_method: Mapped[str] = mapped_column(
        String(20), nullable=False, default=SELECTION_GREEDY
    )
    execution_mode: Mapped[str] = mapped_column(
        String(30), nullable=False, default=EXECUTION_MANUAL_APPROVAL
    )

    schedule_interval_minutes: Mapped[int] = mapped_column(Integer, nullable=False, default=1440)
    verification_budget_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=3600)
    maximum_tests_per_plan: Mapped[int] = mapped_column(Integer, nullable=False, default=5)
    maximum_candidate_count: Mapped[int] = mapped_column(Integer, nullable=False, default=100)
    minimum_estimated_test_cost_seconds: Mapped[int] = mapped_column(
        Integer, nullable=False, default=60
    )
    prediction_max_age_minutes: Mapped[int] = mapped_column(Integer, nullable=False, default=1440)
    verified_backup_retest_interval_hours: Mapped[int] = mapped_column(
        Integer, nullable=False, default=720
    )
    failed_backup_retest_interval_hours: Mapped[int] = mapped_column(
        Integer, nullable=False, default=24
    )
    inconclusive_retest_interval_hours: Mapped[int] = mapped_column(
        Integer, nullable=False, default=6
    )
    # Anti-starvation: an untested backup older than this is overdue and is
    # considered before anything else, whatever the strategy.
    maximum_deferral_hours: Mapped[int] = mapped_column(Integer, nullable=False, default=168)
    include_research_backups: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False
    )

    risk_weight: Mapped[float] = mapped_column(Float, nullable=False, default=1.0)
    uncertainty_weight: Mapped[float] = mapped_column(Float, nullable=False, default=0.5)
    dependency_weight: Mapped[float] = mapped_column(Float, nullable=False, default=0.25)
    urgency_weight: Mapped[float] = mapped_column(Float, nullable=False, default=0.25)
    random_seed: Mapped[int] = mapped_column(Integer, nullable=False, default=42)

    # When the verification scheduler last generated a plan for this policy.
    last_scheduled_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, onupdate=_utcnow
    )

    __table_args__ = (
        CheckConstraint(
            f"scheduling_strategy IN ({STRATEGY_CHECK_VALUES})",
            name="ck_verification_policies_strategy",
        ),
        CheckConstraint(
            f"fallback_strategy IN ({FALLBACK_CHECK_VALUES})",
            name="ck_verification_policies_fallback",
        ),
        CheckConstraint(
            "selection_method IN ('GREEDY', 'KNAPSACK')",
            name="ck_verification_policies_selection",
        ),
        CheckConstraint(
            "execution_mode IN ('MANUAL_APPROVAL', 'AUTOMATIC')",
            name="ck_verification_policies_execution_mode",
        ),
        CheckConstraint(
            "verification_budget_seconds >= 1", name="ck_verification_policies_budget"
        ),
        CheckConstraint(
            "maximum_tests_per_plan >= 1", name="ck_verification_policies_max_tests"
        ),
        CheckConstraint(
            "schedule_interval_minutes >= 15", name="ck_verification_policies_interval"
        ),
        CheckConstraint(
            "risk_weight >= 0 AND uncertainty_weight >= 0 AND dependency_weight >= 0 "
            "AND urgency_weight >= 0",
            name="ck_verification_policies_weights",
        ),
    )


class VerificationPlan(Base):
    """One budget-constrained selection of backups to verify, and its execution."""

    __tablename__ = "verification_plans"

    plan_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    policy_id: Mapped[str | None] = mapped_column(
        ForeignKey("verification_policies.policy_id", ondelete="RESTRICT"), nullable=True
    )
    trigger_type: Mapped[str] = mapped_column(String(20), nullable=False, default="MANUAL")

    requested_strategy: Mapped[str] = mapped_column(String(30), nullable=False)
    actual_strategy: Mapped[str] = mapped_column(String(30), nullable=False)
    # Set whenever actual_strategy differs from requested_strategy.
    fallback_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    model_status: Mapped[str] = mapped_column(
        String(30), nullable=False, default=PLAN_MODEL_NOT_REQUIRED
    )
    # Copied, not foreign-keyed: the plan must stay readable whatever later
    # happens to the model registry.
    model_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    model_version: Mapped[str | None] = mapped_column(String(80), nullable=True)
    feature_schema_version: Mapped[str | None] = mapped_column(String(20), nullable=True)
    selection_method: Mapped[str] = mapped_column(
        String(20), nullable=False, default=SELECTION_GREEDY
    )
    random_seed: Mapped[int | None] = mapped_column(Integer, nullable=True)
    execution_mode: Mapped[str] = mapped_column(
        String(30), nullable=False, default=EXECUTION_MANUAL_APPROVAL
    )
    application_scope: Mapped[str | None] = mapped_column(Text, nullable=True)
    # The effective configuration at generation time, frozen.
    configuration_snapshot: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    configuration_version: Mapped[str] = mapped_column(String(16), nullable=False)
    scheduler_version: Mapped[str] = mapped_column(String(20), nullable=False)

    budget_seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    maximum_tests: Mapped[int] = mapped_column(Integer, nullable=False)
    # Planning-time accounting, in estimated seconds.
    estimated_total_cost_seconds: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    estimated_remaining_seconds: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    # Execution-time accounting, in measured seconds.
    actual_consumed_seconds: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    budget_overrun_seconds: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)

    candidate_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    eligible_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    selected_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    deferred_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    excluded_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    completed_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    passed_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    failed_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    inconclusive_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    skipped_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    status: Mapped[str] = mapped_column(String(30), nullable=False, default=PLAN_DRAFT)
    status_detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, onupdate=_utcnow
    )

    __table_args__ = (
        CheckConstraint(
            f"status IN ({PLAN_STATUS_CHECK_VALUES})", name="ck_verification_plans_status"
        ),
        CheckConstraint(
            f"requested_strategy IN ({STRATEGY_CHECK_VALUES})",
            name="ck_verification_plans_requested_strategy",
        ),
        CheckConstraint(
            f"actual_strategy IN ({STRATEGY_CHECK_VALUES})",
            name="ck_verification_plans_actual_strategy",
        ),
        CheckConstraint(
            f"model_status IN ({MODEL_STATUS_CHECK_VALUES})",
            name="ck_verification_plans_model_status",
        ),
        CheckConstraint(
            "trigger_type IN ('MANUAL', 'SCHEDULED')",
            name="ck_verification_plans_trigger_type",
        ),
        CheckConstraint(
            "estimated_total_cost_seconds <= budget_seconds",
            name="ck_verification_plans_within_budget",
        ),
        Index("ix_verification_plans_status", "status"),
        Index("ix_verification_plans_policy_id", "policy_id"),
        Index("ix_verification_plans_created_at", "created_at"),
    )


class VerificationPlanItem(Base):
    """One candidate backup's decision within one plan, and its outcome.

    Nullable prediction columns are null whenever no prediction was used.
    They are never filled with a placeholder.
    """

    __tablename__ = "verification_plan_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    plan_id: Mapped[str] = mapped_column(
        ForeignKey("verification_plans.plan_id", ondelete="CASCADE"), nullable=False
    )
    backup_id: Mapped[str] = mapped_column(
        ForeignKey("backups.backup_id", ondelete="RESTRICT"), nullable=False
    )
    application_id: Mapped[str] = mapped_column(String(64), nullable=False)

    # Planning-time evidence.
    backup_created_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    verification_status_at_planning: Mapped[str | None] = mapped_column(
        String(30), nullable=True
    )
    last_verification_at_planning: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    prediction_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    prediction_status: Mapped[str | None] = mapped_column(String(40), nullable=True)
    prediction_model_version: Mapped[str | None] = mapped_column(String(80), nullable=True)
    predicted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    failure_probability: Mapped[float | None] = mapped_column(Float, nullable=True)
    uncertainty_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    input_quality_flags: Mapped[str | None] = mapped_column(Text, nullable=True)
    criticality_label: Mapped[str | None] = mapped_column(String(20), nullable=True)
    application_criticality: Mapped[float | None] = mapped_column(Float, nullable=True)
    dependency_indicator: Mapped[float | None] = mapped_column(Float, nullable=True)
    urgency_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    overdue: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    rule_findings: Mapped[str | None] = mapped_column(Text, nullable=True)

    estimated_cost_seconds: Mapped[float | None] = mapped_column(Float, nullable=True)
    cost_estimation_method: Mapped[str | None] = mapped_column(String(60), nullable=True)
    cost_sample_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cost_quality_flags: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Score components, kept apart so a decision can be explained.
    risk_component: Mapped[float | None] = mapped_column(Float, nullable=True)
    uncertainty_component: Mapped[float | None] = mapped_column(Float, nullable=True)
    dependency_component: Mapped[float | None] = mapped_column(Float, nullable=True)
    urgency_component: Mapped[float | None] = mapped_column(Float, nullable=True)
    utility_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    priority_score: Mapped[float | None] = mapped_column(Float, nullable=True)

    candidate_rank: Mapped[int | None] = mapped_column(Integer, nullable=True)
    selection_rank: Mapped[int | None] = mapped_column(Integer, nullable=True)
    decision: Mapped[str] = mapped_column(String(20), nullable=False, default=DECISION_EXCLUDED)
    decision_reasons: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    explanation: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Execution.
    execution_status: Mapped[str] = mapped_column(
        String(20), nullable=False, default=ITEM_NOT_SCHEDULED
    )
    # True while an approved, running or interrupted plan holds this backup.
    # A partial unique index makes a second concurrent reservation impossible.
    reservation_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    verification_id: Mapped[str | None] = mapped_column(
        ForeignKey("verification_runs.verification_id", ondelete="RESTRICT"), nullable=True
    )
    verification_outcome: Mapped[str | None] = mapped_column(String(20), nullable=True)
    actual_cost_seconds: Mapped[float | None] = mapped_column(Float, nullable=True)
    dispatched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    execution_detail: Mapped[str | None] = mapped_column(Text, nullable=True)

    __table_args__ = (
        CheckConstraint(
            "decision IN ('SELECTED', 'DEFERRED', 'EXCLUDED')",
            name="ck_verification_plan_items_decision",
        ),
        CheckConstraint(
            f"execution_status IN ({ITEM_STATUS_CHECK_VALUES})",
            name="ck_verification_plan_items_execution_status",
        ),
        CheckConstraint(
            "failure_probability IS NULL OR "
            "(failure_probability >= 0.0 AND failure_probability <= 1.0)",
            name="ck_verification_plan_items_probability",
        ),
        CheckConstraint(
            "estimated_cost_seconds IS NULL OR estimated_cost_seconds > 0",
            name="ck_verification_plan_items_cost",
        ),
        Index("ix_verification_plan_items_plan_id", "plan_id"),
        Index("ix_verification_plan_items_backup_id", "backup_id"),
        Index(
            "uq_verification_plan_items_active_reservation",
            "backup_id",
            unique=True,
            sqlite_where=text("reservation_active = 1"),
            postgresql_where=text("reservation_active"),
        ),
    )
