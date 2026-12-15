"""Create backup, backup policy, job and job log tables.

Revision ID: 0002
Revises: 0001
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "backups",
        sa.Column("backup_id", sa.String(length=64), nullable=False),
        sa.Column("application_id", sa.String(length=64), nullable=False),
        sa.Column("backup_type", sa.String(length=20), nullable=False),
        sa.Column("trigger_type", sa.String(length=20), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("verification_status", sa.String(length=20), nullable=False),
        sa.Column("consistency_mode", sa.String(length=40), nullable=False),
        sa.Column("backup_method", sa.String(length=40), nullable=False),
        sa.Column("repository_bucket", sa.String(length=200), nullable=False),
        sa.Column("repository_prefix", sa.String(length=500), nullable=False),
        sa.Column("manifest_location", sa.String(length=600), nullable=True),
        sa.Column("database_size_bytes", sa.BigInteger(), nullable=True),
        sa.Column("database_sha256", sa.String(length=64), nullable=True),
        sa.Column("object_storage_size_bytes", sa.BigInteger(), nullable=True),
        sa.Column("total_size_bytes", sa.BigInteger(), nullable=True),
        sa.Column("file_count", sa.Integer(), nullable=False),
        sa.Column("warning_count", sa.Integer(), nullable=False),
        sa.Column("size_change_bytes", sa.BigInteger(), nullable=True),
        sa.Column("size_change_ratio", sa.Float(), nullable=True),
        sa.Column("file_count_change", sa.Integer(), nullable=True),
        sa.Column("previous_backup_id", sa.String(length=64), nullable=True),
        sa.Column("database_type", sa.String(length=30), nullable=False),
        sa.Column("application_criticality", sa.String(length=20), nullable=False),
        sa.Column("application_schema_version", sa.String(length=100), nullable=True),
        sa.Column("database_server_version", sa.String(length=100), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("duration_seconds", sa.Float(), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("backup_type IN ('FULL')", name="ck_backups_type"),
        sa.CheckConstraint(
            "status IN ('QUEUED', 'RUNNING', 'COMPLETED', 'FAILED')", name="ck_backups_status"
        ),
        sa.CheckConstraint(
            "trigger_type IN ('MANUAL', 'SCHEDULED')", name="ck_backups_trigger_type"
        ),
        sa.CheckConstraint(
            "verification_status IN ('UNTESTED')", name="ck_backups_verification_status"
        ),
        sa.ForeignKeyConstraint(
            ["application_id"], ["applications.application_id"], ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("backup_id"),
        sa.UniqueConstraint(
            "repository_bucket", "repository_prefix", name="uq_backups_repo_location"
        ),
    )
    op.create_index("ix_backups_application_id", "backups", ["application_id"])
    op.create_index("ix_backups_status", "backups", ["status"])
    op.create_index("ix_backups_created_at", "backups", ["created_at"])

    op.create_table(
        "backup_policies",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("application_id", sa.String(length=64), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("schedule_interval_minutes", sa.Integer(), nullable=False),
        sa.Column("retention_days", sa.Integer(), nullable=False),
        sa.Column("rpo_minutes", sa.Integer(), nullable=False),
        sa.Column("rto_minutes", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("retention_days >= 1", name="ck_policies_retention_minimum"),
        sa.CheckConstraint("rpo_minutes >= 1", name="ck_policies_rpo_minimum"),
        sa.CheckConstraint("rto_minutes >= 1", name="ck_policies_rto_minimum"),
        sa.CheckConstraint(
            "schedule_interval_minutes >= 5", name="ck_policies_interval_minimum"
        ),
        sa.ForeignKeyConstraint(
            ["application_id"], ["applications.application_id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("application_id"),
    )

    op.create_table(
        "jobs",
        sa.Column("job_id", sa.String(length=64), nullable=False),
        sa.Column("job_type", sa.String(length=30), nullable=False),
        sa.Column("application_id", sa.String(length=64), nullable=False),
        sa.Column("backup_id", sa.String(length=64), nullable=True),
        sa.Column("state", sa.String(length=20), nullable=False),
        sa.Column("stage", sa.String(length=40), nullable=False),
        sa.Column("trigger_type", sa.String(length=20), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("worker_id", sa.String(length=100), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.CheckConstraint(
            "state IN ('QUEUED', 'RUNNING', 'SUCCEEDED', 'FAILED', 'INTERRUPTED')",
            name="ck_jobs_state",
        ),
        sa.ForeignKeyConstraint(["backup_id"], ["backups.backup_id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["application_id"], ["applications.application_id"], ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("job_id"),
    )
    op.create_index("ix_jobs_state", "jobs", ["state"])
    op.create_index("ix_jobs_application_id", "jobs", ["application_id"])
    op.create_index("ix_jobs_created_at", "jobs", ["created_at"])

    op.create_table(
        "job_logs",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("job_id", sa.String(length=64), nullable=False),
        sa.Column("backup_id", sa.String(length=64), nullable=True),
        sa.Column("stage", sa.String(length=40), nullable=False),
        sa.Column("severity", sa.String(length=10), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("severity IN ('INFO', 'WARNING', 'ERROR')", name="ck_job_logs_severity"),
        sa.ForeignKeyConstraint(["job_id"], ["jobs.job_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_job_logs_job_id", "job_logs", ["job_id"])


def downgrade() -> None:
    op.drop_index("ix_job_logs_job_id", table_name="job_logs")
    op.drop_table("job_logs")
    op.drop_index("ix_jobs_created_at", table_name="jobs")
    op.drop_index("ix_jobs_application_id", table_name="jobs")
    op.drop_index("ix_jobs_state", table_name="jobs")
    op.drop_table("jobs")
    op.drop_table("backup_policies")
    op.drop_index("ix_backups_created_at", table_name="backups")
    op.drop_index("ix_backups_status", table_name="backups")
    op.drop_index("ix_backups_application_id", table_name="backups")
    op.drop_table("backups")
