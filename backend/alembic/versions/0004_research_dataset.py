"""Add research runs, scenarios, feature snapshots and dataset versions.

Revision ID: 0004
Revises: 0003

Purely additive: four new tables and nothing else. No existing table is
altered, so no batch rebuild is required and none of the Phase 2 or Phase 3
indexes can be disturbed by this revision.

``feature_snapshots`` stores its features as a JSON document rather than as
columns. The feature set is expected to change between schema versions, and
a versioned document keeps an old snapshot readable under the definition it
was captured with instead of silently reinterpreting it.
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

RUN_STATUS_CHECK = (
    "status IN ('PENDING', 'RUNNING', 'COMPLETED', 'FAILED', 'INTERRUPTED', 'CANCELLED')"
)
SCENARIO_STATUS_CHECK = (
    "status IN ('PENDING', 'GENERATING', 'BACKING_UP', 'VERIFYING', 'COMPLETED', "
    "'FAILED', 'SKIPPED', 'INTERRUPTED')"
)
SEVERITY_CHECK = "fault_severity IN ('NONE', 'LOW', 'MEDIUM', 'HIGH')"
QUALITY_CHECK = "quality_status IN ('UNKNOWN', 'OK', 'WARNING', 'UNUSABLE')"


def upgrade() -> None:
    op.create_table(
        "research_runs",
        sa.Column("research_run_id", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("config_name", sa.String(length=100), nullable=False),
        sa.Column("configuration", sa.Text(), nullable=False),
        sa.Column("seed", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("stage", sa.String(length=60), nullable=True),
        sa.Column("total_scenarios", sa.Integer(), nullable=False),
        sa.Column("completed_scenarios", sa.Integer(), nullable=False),
        sa.Column("excluded_scenarios", sa.Integer(), nullable=False),
        sa.Column("error_count", sa.Integer(), nullable=False),
        sa.Column("generated_bytes", sa.BigInteger(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("duration_seconds", sa.Float(), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("research_run_id"),
        sa.CheckConstraint(RUN_STATUS_CHECK, name="ck_research_runs_status"),
        sa.CheckConstraint("seed >= 0", name="ck_research_runs_seed_non_negative"),
    )
    op.create_index("ix_research_runs_status", "research_runs", ["status"])
    op.create_index("ix_research_runs_created_at", "research_runs", ["created_at"])

    op.create_table(
        "research_scenarios",
        sa.Column("scenario_id", sa.String(length=64), nullable=False),
        sa.Column("research_run_id", sa.String(length=64), nullable=False),
        sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("workload_group_id", sa.String(length=64), nullable=False),
        sa.Column("workload_profile", sa.String(length=20), nullable=False),
        sa.Column("scenario_type", sa.String(length=40), nullable=False),
        sa.Column("fault_severity", sa.String(length=20), nullable=False),
        sa.Column("generation_seed", sa.Integer(), nullable=False),
        sa.Column("application_id", sa.String(length=64), nullable=True),
        sa.Column("backup_id", sa.String(length=64), nullable=True),
        sa.Column("verification_id", sa.String(length=64), nullable=True),
        sa.Column("expected_outcome", sa.String(length=20), nullable=False),
        sa.Column("actual_outcome", sa.String(length=20), nullable=True),
        sa.Column("outcome_matched_expectation", sa.Boolean(), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("exclusion_reason", sa.String(length=60), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("scenario_id"),
        sa.ForeignKeyConstraint(
            ["research_run_id"],
            ["research_runs.research_run_id"],
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(SCENARIO_STATUS_CHECK, name="ck_research_scenarios_status"),
        sa.CheckConstraint(SEVERITY_CHECK, name="ck_research_scenarios_fault_severity"),
    )
    op.create_index("ix_research_scenarios_run", "research_scenarios", ["research_run_id"])
    op.create_index("ix_research_scenarios_group", "research_scenarios", ["workload_group_id"])
    op.create_index("ix_research_scenarios_backup_id", "research_scenarios", ["backup_id"])
    op.create_index("ix_research_scenarios_status", "research_scenarios", ["status"])

    op.create_table(
        "feature_snapshots",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("backup_id", sa.String(length=64), nullable=False),
        sa.Column("scenario_id", sa.String(length=64), nullable=True),
        sa.Column("verification_id", sa.String(length=64), nullable=True),
        sa.Column("feature_schema_version", sa.String(length=20), nullable=False),
        sa.Column("captured_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("features", sa.Text(), nullable=False),
        sa.Column("provenance", sa.Text(), nullable=True),
        sa.Column("deterministic_findings", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(
            ["scenario_id"],
            ["research_scenarios.scenario_id"],
            ondelete="SET NULL",
        ),
        sa.UniqueConstraint(
            "backup_id", "verification_id", name="uq_feature_snapshots_backup_verification"
        ),
    )
    op.create_index("ix_feature_snapshots_backup_id", "feature_snapshots", ["backup_id"])
    op.create_index("ix_feature_snapshots_scenario_id", "feature_snapshots", ["scenario_id"])

    op.create_table(
        "dataset_versions",
        sa.Column("dataset_id", sa.String(length=64), nullable=False),
        sa.Column("dataset_name", sa.String(length=100), nullable=False),
        sa.Column("dataset_version", sa.String(length=40), nullable=False),
        sa.Column("feature_schema_version", sa.String(length=20), nullable=False),
        sa.Column("source_research_runs", sa.Text(), nullable=False),
        sa.Column("row_count", sa.Integer(), nullable=False),
        sa.Column("excluded_row_count", sa.Integer(), nullable=False),
        sa.Column("healthy_count", sa.Integer(), nullable=False),
        sa.Column("failed_count", sa.Integer(), nullable=False),
        sa.Column("feature_count", sa.Integer(), nullable=False),
        sa.Column("group_count", sa.Integer(), nullable=False),
        sa.Column("export_location", sa.String(length=300), nullable=False),
        sa.Column("checksum", sa.String(length=64), nullable=True),
        sa.Column("split_seed", sa.Integer(), nullable=True),
        sa.Column("train_count", sa.Integer(), nullable=True),
        sa.Column("validation_count", sa.Integer(), nullable=True),
        sa.Column("test_count", sa.Integer(), nullable=True),
        sa.Column("holdout_count", sa.Integer(), nullable=True),
        sa.Column("quality_report", sa.Text(), nullable=True),
        sa.Column("quality_status", sa.String(length=20), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("dataset_id"),
        sa.UniqueConstraint(
            "dataset_name", "dataset_version", name="uq_dataset_versions_name_version"
        ),
        sa.CheckConstraint(QUALITY_CHECK, name="ck_dataset_versions_quality_status"),
    )
    op.create_index("ix_dataset_versions_created_at", "dataset_versions", ["created_at"])


def downgrade() -> None:
    """Drop the research tables.

    Child tables first, so the foreign keys are satisfied on a backend that
    enforces them. Exported dataset files on disk are deliberately left
    alone: a schema downgrade is not authorisation to delete research data.
    """
    op.drop_index("ix_dataset_versions_created_at", table_name="dataset_versions")
    op.drop_table("dataset_versions")

    op.drop_index("ix_feature_snapshots_scenario_id", table_name="feature_snapshots")
    op.drop_index("ix_feature_snapshots_backup_id", table_name="feature_snapshots")
    op.drop_table("feature_snapshots")

    op.drop_index("ix_research_scenarios_status", table_name="research_scenarios")
    op.drop_index("ix_research_scenarios_backup_id", table_name="research_scenarios")
    op.drop_index("ix_research_scenarios_group", table_name="research_scenarios")
    op.drop_index("ix_research_scenarios_run", table_name="research_scenarios")
    op.drop_table("research_scenarios")

    op.drop_index("ix_research_runs_created_at", table_name="research_runs")
    op.drop_index("ix_research_runs_status", table_name="research_runs")
    op.drop_table("research_runs")
