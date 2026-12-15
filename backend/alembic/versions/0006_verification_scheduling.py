"""Add verification policies, plans and plan items.

Revision ID: 0006
Revises: 0005

Purely additive: three new tables and their indexes. No existing table is
altered, so no batch rebuild is required and no Phase 2-5 index can be
disturbed.

Nothing is added to ``backups``. A plan's decision to select a backup is a
reason to test it, not a verification result, and the only path that may
change ``backups.verification_status`` remains an executed verification.

``uq_verification_plan_items_active_reservation`` is a partial unique index:
at most one plan item may hold an active reservation on a backup at a time,
so two approved plans can never both dispatch the same backup.
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None

STRATEGIES = (
    "'RANDOM', 'NEWEST_FIRST', 'PERIODIC', 'RULE_BASED', 'RISK_ONLY', 'UNCERTAINTY_AWARE'"
)
FALLBACKS = "'RULE_BASED', 'PERIODIC', 'NEWEST_FIRST', 'RANDOM'"
PLAN_STATUSES = (
    "'DRAFT', 'APPROVED', 'RUNNING', 'COMPLETED', 'PARTIALLY_COMPLETED', "
    "'FAILED', 'CANCELLED', 'INTERRUPTED'"
)
ITEM_STATUSES = (
    "'NOT_SCHEDULED', 'PENDING', 'DISPATCHED', 'COMPLETED', 'SKIPPED', 'CANCELLED'"
)
MODEL_STATUSES = (
    "'AVAILABLE', 'MODEL_UNAVAILABLE', 'NO_PREDICTIONS_AVAILABLE', 'NOT_REQUIRED'"
)


def upgrade() -> None:
    op.create_table(
        "verification_policies",
        sa.Column("policy_id", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.text("0")),
        sa.Column("application_scope", sa.Text(), nullable=True),
        sa.Column(
            "scheduling_strategy",
            sa.String(length=30),
            nullable=False,
            server_default="UNCERTAINTY_AWARE",
        ),
        sa.Column(
            "fallback_strategy", sa.String(length=30), nullable=False, server_default="RULE_BASED"
        ),
        sa.Column(
            "selection_method", sa.String(length=20), nullable=False, server_default="GREEDY"
        ),
        sa.Column(
            "execution_mode",
            sa.String(length=30),
            nullable=False,
            server_default="MANUAL_APPROVAL",
        ),
        sa.Column(
            "schedule_interval_minutes", sa.Integer(), nullable=False, server_default="1440"
        ),
        sa.Column(
            "verification_budget_seconds", sa.Integer(), nullable=False, server_default="3600"
        ),
        sa.Column("maximum_tests_per_plan", sa.Integer(), nullable=False, server_default="5"),
        sa.Column("maximum_candidate_count", sa.Integer(), nullable=False, server_default="100"),
        sa.Column(
            "minimum_estimated_test_cost_seconds",
            sa.Integer(),
            nullable=False,
            server_default="60",
        ),
        sa.Column(
            "prediction_max_age_minutes", sa.Integer(), nullable=False, server_default="1440"
        ),
        sa.Column(
            "verified_backup_retest_interval_hours",
            sa.Integer(),
            nullable=False,
            server_default="720",
        ),
        sa.Column(
            "failed_backup_retest_interval_hours",
            sa.Integer(),
            nullable=False,
            server_default="24",
        ),
        sa.Column(
            "inconclusive_retest_interval_hours",
            sa.Integer(),
            nullable=False,
            server_default="6",
        ),
        sa.Column("maximum_deferral_hours", sa.Integer(), nullable=False, server_default="168"),
        sa.Column(
            "include_research_backups",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column("risk_weight", sa.Float(), nullable=False, server_default="1.0"),
        sa.Column("uncertainty_weight", sa.Float(), nullable=False, server_default="0.5"),
        sa.Column("dependency_weight", sa.Float(), nullable=False, server_default="0.25"),
        sa.Column("urgency_weight", sa.Float(), nullable=False, server_default="0.25"),
        sa.Column("random_seed", sa.Integer(), nullable=False, server_default="42"),
        sa.Column("last_scheduled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("policy_id"),
        sa.UniqueConstraint("name"),
        sa.CheckConstraint(
            f"scheduling_strategy IN ({STRATEGIES})", name="ck_verification_policies_strategy"
        ),
        sa.CheckConstraint(
            f"fallback_strategy IN ({FALLBACKS})", name="ck_verification_policies_fallback"
        ),
        sa.CheckConstraint(
            "selection_method IN ('GREEDY', 'KNAPSACK')",
            name="ck_verification_policies_selection",
        ),
        sa.CheckConstraint(
            "execution_mode IN ('MANUAL_APPROVAL', 'AUTOMATIC')",
            name="ck_verification_policies_execution_mode",
        ),
        sa.CheckConstraint(
            "verification_budget_seconds >= 1", name="ck_verification_policies_budget"
        ),
        sa.CheckConstraint(
            "maximum_tests_per_plan >= 1", name="ck_verification_policies_max_tests"
        ),
        sa.CheckConstraint(
            "schedule_interval_minutes >= 15", name="ck_verification_policies_interval"
        ),
        sa.CheckConstraint(
            "risk_weight >= 0 AND uncertainty_weight >= 0 AND dependency_weight >= 0 "
            "AND urgency_weight >= 0",
            name="ck_verification_policies_weights",
        ),
    )

    op.create_table(
        "verification_plans",
        sa.Column("plan_id", sa.String(length=64), nullable=False),
        sa.Column("policy_id", sa.String(length=64), nullable=True),
        sa.Column("trigger_type", sa.String(length=20), nullable=False, server_default="MANUAL"),
        sa.Column("requested_strategy", sa.String(length=30), nullable=False),
        sa.Column("actual_strategy", sa.String(length=30), nullable=False),
        sa.Column("fallback_reason", sa.Text(), nullable=True),
        sa.Column(
            "model_status", sa.String(length=30), nullable=False, server_default="NOT_REQUIRED"
        ),
        sa.Column("model_id", sa.String(length=64), nullable=True),
        sa.Column("model_version", sa.String(length=80), nullable=True),
        sa.Column("feature_schema_version", sa.String(length=20), nullable=True),
        sa.Column(
            "selection_method", sa.String(length=20), nullable=False, server_default="GREEDY"
        ),
        sa.Column("random_seed", sa.Integer(), nullable=True),
        sa.Column(
            "execution_mode",
            sa.String(length=30),
            nullable=False,
            server_default="MANUAL_APPROVAL",
        ),
        sa.Column("application_scope", sa.Text(), nullable=True),
        sa.Column("configuration_snapshot", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("configuration_version", sa.String(length=16), nullable=False),
        sa.Column("scheduler_version", sa.String(length=20), nullable=False),
        sa.Column("budget_seconds", sa.Integer(), nullable=False),
        sa.Column("maximum_tests", sa.Integer(), nullable=False),
        sa.Column(
            "estimated_total_cost_seconds", sa.Float(), nullable=False, server_default="0"
        ),
        sa.Column("estimated_remaining_seconds", sa.Float(), nullable=False, server_default="0"),
        sa.Column("actual_consumed_seconds", sa.Float(), nullable=False, server_default="0"),
        sa.Column("budget_overrun_seconds", sa.Float(), nullable=False, server_default="0"),
        sa.Column("candidate_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("eligible_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("selected_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("deferred_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("excluded_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("completed_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("passed_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("failed_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("inconclusive_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("skipped_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("status", sa.String(length=30), nullable=False, server_default="DRAFT"),
        sa.Column("status_detail", sa.Text(), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cancelled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("plan_id"),
        sa.ForeignKeyConstraint(
            ["policy_id"], ["verification_policies.policy_id"], ondelete="RESTRICT"
        ),
        sa.CheckConstraint(f"status IN ({PLAN_STATUSES})", name="ck_verification_plans_status"),
        sa.CheckConstraint(
            f"requested_strategy IN ({STRATEGIES})",
            name="ck_verification_plans_requested_strategy",
        ),
        sa.CheckConstraint(
            f"actual_strategy IN ({STRATEGIES})",
            name="ck_verification_plans_actual_strategy",
        ),
        sa.CheckConstraint(
            f"model_status IN ({MODEL_STATUSES})", name="ck_verification_plans_model_status"
        ),
        sa.CheckConstraint(
            "trigger_type IN ('MANUAL', 'SCHEDULED')",
            name="ck_verification_plans_trigger_type",
        ),
        sa.CheckConstraint(
            "estimated_total_cost_seconds <= budget_seconds",
            name="ck_verification_plans_within_budget",
        ),
    )
    op.create_index("ix_verification_plans_status", "verification_plans", ["status"])
    op.create_index("ix_verification_plans_policy_id", "verification_plans", ["policy_id"])
    op.create_index("ix_verification_plans_created_at", "verification_plans", ["created_at"])

    op.create_table(
        "verification_plan_items",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("plan_id", sa.String(length=64), nullable=False),
        sa.Column("backup_id", sa.String(length=64), nullable=False),
        sa.Column("application_id", sa.String(length=64), nullable=False),
        sa.Column("backup_created_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("verification_status_at_planning", sa.String(length=30), nullable=True),
        sa.Column("last_verification_at_planning", sa.DateTime(timezone=True), nullable=True),
        sa.Column("prediction_id", sa.String(length=64), nullable=True),
        sa.Column("prediction_status", sa.String(length=40), nullable=True),
        sa.Column("prediction_model_version", sa.String(length=80), nullable=True),
        sa.Column("predicted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("failure_probability", sa.Float(), nullable=True),
        sa.Column("uncertainty_score", sa.Float(), nullable=True),
        sa.Column("input_quality_flags", sa.Text(), nullable=True),
        sa.Column("criticality_label", sa.String(length=20), nullable=True),
        sa.Column("application_criticality", sa.Float(), nullable=True),
        sa.Column("dependency_indicator", sa.Float(), nullable=True),
        sa.Column("urgency_score", sa.Float(), nullable=True),
        sa.Column("overdue", sa.Boolean(), nullable=False, server_default=sa.text("0")),
        sa.Column("rule_findings", sa.Text(), nullable=True),
        sa.Column("estimated_cost_seconds", sa.Float(), nullable=True),
        sa.Column("cost_estimation_method", sa.String(length=60), nullable=True),
        sa.Column("cost_sample_count", sa.Integer(), nullable=True),
        sa.Column("cost_quality_flags", sa.Text(), nullable=True),
        sa.Column("risk_component", sa.Float(), nullable=True),
        sa.Column("uncertainty_component", sa.Float(), nullable=True),
        sa.Column("dependency_component", sa.Float(), nullable=True),
        sa.Column("urgency_component", sa.Float(), nullable=True),
        sa.Column("utility_score", sa.Float(), nullable=True),
        sa.Column("priority_score", sa.Float(), nullable=True),
        sa.Column("candidate_rank", sa.Integer(), nullable=True),
        sa.Column("selection_rank", sa.Integer(), nullable=True),
        sa.Column("decision", sa.String(length=20), nullable=False, server_default="EXCLUDED"),
        sa.Column("decision_reasons", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("explanation", sa.Text(), nullable=True),
        sa.Column(
            "execution_status",
            sa.String(length=20),
            nullable=False,
            server_default="NOT_SCHEDULED",
        ),
        sa.Column(
            "reservation_active", sa.Boolean(), nullable=False, server_default=sa.text("0")
        ),
        sa.Column("verification_id", sa.String(length=64), nullable=True),
        sa.Column("verification_outcome", sa.String(length=20), nullable=True),
        sa.Column("actual_cost_seconds", sa.Float(), nullable=True),
        sa.Column("dispatched_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("execution_detail", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(
            ["plan_id"], ["verification_plans.plan_id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(["backup_id"], ["backups.backup_id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["verification_id"], ["verification_runs.verification_id"], ondelete="RESTRICT"
        ),
        sa.CheckConstraint(
            "decision IN ('SELECTED', 'DEFERRED', 'EXCLUDED')",
            name="ck_verification_plan_items_decision",
        ),
        sa.CheckConstraint(
            f"execution_status IN ({ITEM_STATUSES})",
            name="ck_verification_plan_items_execution_status",
        ),
        sa.CheckConstraint(
            "failure_probability IS NULL OR "
            "(failure_probability >= 0.0 AND failure_probability <= 1.0)",
            name="ck_verification_plan_items_probability",
        ),
        sa.CheckConstraint(
            "estimated_cost_seconds IS NULL OR estimated_cost_seconds > 0",
            name="ck_verification_plan_items_cost",
        ),
    )
    op.create_index(
        "ix_verification_plan_items_plan_id", "verification_plan_items", ["plan_id"]
    )
    op.create_index(
        "ix_verification_plan_items_backup_id", "verification_plan_items", ["backup_id"]
    )
    op.create_index(
        "uq_verification_plan_items_active_reservation",
        "verification_plan_items",
        ["backup_id"],
        unique=True,
        sqlite_where=sa.text("reservation_active = 1"),
        postgresql_where=sa.text("reservation_active"),
    )


def downgrade() -> None:
    op.drop_index(
        "uq_verification_plan_items_active_reservation", table_name="verification_plan_items"
    )
    op.drop_index("ix_verification_plan_items_backup_id", table_name="verification_plan_items")
    op.drop_index("ix_verification_plan_items_plan_id", table_name="verification_plan_items")
    op.drop_table("verification_plan_items")

    op.drop_index("ix_verification_plans_created_at", table_name="verification_plans")
    op.drop_index("ix_verification_plans_policy_id", table_name="verification_plans")
    op.drop_index("ix_verification_plans_status", table_name="verification_plans")
    op.drop_table("verification_plans")

    op.drop_table("verification_policies")
