"""Add recovery verification runs and checks, and widen backup verification status.

Revision ID: 0003
Revises: 0002

Phase 2 could only ever record ``UNTESTED``, enforced by a CHECK constraint.
Phase 3 actually verifies backups, so that constraint is widened here. SQLite
cannot alter a CHECK constraint in place, so the backups and jobs tables are
rebuilt through batch mode. ``copy_from`` supplies the exact 0002 shape rather
than relying on reflection, so the rebuild cannot silently lose a constraint.
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

OLD_VERIFICATION_CHECK = "verification_status IN ('UNTESTED')"
NEW_VERIFICATION_CHECK = (
    "verification_status IN ('UNTESTED', 'VERIFYING', 'VERIFIED', "
    "'VERIFICATION_FAILED', 'INCONCLUSIVE')"
)


def _backups_table_0002() -> sa.Table:
    """The backups table exactly as revision 0002 created it."""
    return sa.Table(
        "backups",
        sa.MetaData(),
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
        sa.PrimaryKeyConstraint("backup_id"),
        sa.ForeignKeyConstraint(
            ["application_id"], ["applications.application_id"], ondelete="RESTRICT"
        ),
        sa.UniqueConstraint(
            "repository_bucket", "repository_prefix", name="uq_backups_repo_location"
        ),
        sa.CheckConstraint(
            "status IN ('QUEUED', 'RUNNING', 'COMPLETED', 'FAILED')",
            name="ck_backups_status",
        ),
        sa.CheckConstraint("backup_type IN ('FULL')", name="ck_backups_type"),
        sa.CheckConstraint(
            "trigger_type IN ('MANUAL', 'SCHEDULED')", name="ck_backups_trigger_type"
        ),
        sa.CheckConstraint(
            OLD_VERIFICATION_CHECK, name="ck_backups_verification_status"
        ),
        # Batch mode rebuilds the table from this definition, so the 0002
        # indexes must be declared here or the rebuild would silently drop
        # them.
        sa.Index("ix_backups_application_id", "application_id"),
        sa.Index("ix_backups_status", "status"),
        sa.Index("ix_backups_created_at", "created_at"),
    )


def _jobs_table_0002() -> sa.Table:
    """The jobs table exactly as revision 0002 created it."""
    return sa.Table(
        "jobs",
        sa.MetaData(),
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
        sa.PrimaryKeyConstraint("job_id"),
        sa.ForeignKeyConstraint(
            ["application_id"], ["applications.application_id"], ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(["backup_id"], ["backups.backup_id"], ondelete="RESTRICT"),
        sa.CheckConstraint(
            "state IN ('QUEUED', 'RUNNING', 'SUCCEEDED', 'FAILED', 'INTERRUPTED')",
            name="ck_jobs_state",
        ),
        sa.Index("ix_jobs_state", "state"),
        sa.Index("ix_jobs_application_id", "application_id"),
        sa.Index("ix_jobs_created_at", "created_at"),
    )


def upgrade() -> None:
    op.create_table(
        "verification_runs",
        sa.Column("verification_id", sa.String(length=64), nullable=False),
        sa.Column("backup_id", sa.String(length=64), nullable=False),
        sa.Column("application_id", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("stage", sa.String(length=50), nullable=False),
        sa.Column("trigger_type", sa.String(length=20), nullable=False),
        sa.Column("failure_category", sa.String(length=60), nullable=True),
        sa.Column("failure_summary", sa.Text(), nullable=True),
        sa.Column("backup_readable", sa.Boolean(), nullable=True),
        sa.Column("restore_succeeded", sa.Boolean(), nullable=True),
        sa.Column("application_recovered", sa.Boolean(), nullable=True),
        sa.Column("checks_total", sa.Integer(), nullable=False),
        sa.Column("checks_passed", sa.Integer(), nullable=False),
        sa.Column("checks_failed", sa.Integer(), nullable=False),
        sa.Column("checks_errored", sa.Integer(), nullable=False),
        sa.Column("checks_skipped", sa.Integer(), nullable=False),
        sa.Column("rows_restored", sa.BigInteger(), nullable=True),
        sa.Column("objects_restored", sa.Integer(), nullable=True),
        sa.Column("bytes_restored", sa.BigInteger(), nullable=True),
        sa.Column("database_restore_seconds", sa.Float(), nullable=True),
        sa.Column("object_restore_seconds", sa.Float(), nullable=True),
        sa.Column("validation_seconds", sa.Float(), nullable=True),
        sa.Column("recovery_time_seconds", sa.Float(), nullable=True),
        sa.Column("recovery_database_name", sa.String(length=100), nullable=True),
        sa.Column("recovery_bucket", sa.String(length=200), nullable=True),
        sa.Column("recovery_prefix", sa.String(length=300), nullable=True),
        sa.Column("cleanup_status", sa.String(length=20), nullable=False),
        sa.Column("cleanup_error", sa.Text(), nullable=True),
        sa.Column("queued_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("duration_seconds", sa.Float(), nullable=True),
        sa.PrimaryKeyConstraint("verification_id"),
        sa.ForeignKeyConstraint(["backup_id"], ["backups.backup_id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["application_id"], ["applications.application_id"], ondelete="RESTRICT"
        ),
        sa.CheckConstraint(
            "status IN ('QUEUED', 'RUNNING', 'PASSED', 'FAILED', 'ERROR', 'INTERRUPTED')",
            name="ck_verification_runs_status",
        ),
        sa.CheckConstraint(
            "trigger_type IN ('MANUAL', 'SCHEDULED')",
            name="ck_verification_runs_trigger_type",
        ),
        sa.CheckConstraint(
            "cleanup_status IN ('PENDING', 'COMPLETED', 'PARTIAL', 'FAILED', 'SKIPPED')",
            name="ck_verification_runs_cleanup_status",
        ),
    )
    op.create_index(
        "ix_verification_runs_backup_id", "verification_runs", ["backup_id"], unique=False
    )
    op.create_index(
        "ix_verification_runs_application_id",
        "verification_runs",
        ["application_id"],
        unique=False,
    )
    op.create_index(
        "ix_verification_runs_status", "verification_runs", ["status"], unique=False
    )
    op.create_index(
        "ix_verification_runs_queued_at", "verification_runs", ["queued_at"], unique=False
    )

    op.create_table(
        "verification_checks",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("verification_id", sa.String(length=64), nullable=False),
        sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("check_type", sa.String(length=40), nullable=False),
        sa.Column("level", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("expected", sa.Text(), nullable=True),
        sa.Column("actual", sa.Text(), nullable=True),
        sa.Column("detail", sa.Text(), nullable=True),
        sa.Column("items_checked", sa.Integer(), nullable=True),
        sa.Column("items_failed", sa.Integer(), nullable=True),
        sa.Column("duration_seconds", sa.Float(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(
            ["verification_id"],
            ["verification_runs.verification_id"],
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(
            "status IN ('PASSED', 'FAILED', 'ERROR', 'SKIPPED')",
            name="ck_verification_checks_status",
        ),
        sa.CheckConstraint("level BETWEEN 1 AND 5", name="ck_verification_checks_level"),
    )
    op.create_index(
        "ix_verification_checks_verification_id",
        "verification_checks",
        ["verification_id"],
        unique=False,
    )

    with op.batch_alter_table(
        "backups", copy_from=_backups_table_0002(), recreate="always"
    ) as batch:
        batch.add_column(sa.Column("last_verification_id", sa.String(length=64), nullable=True))
        batch.add_column(
            sa.Column("last_verification_at", sa.DateTime(timezone=True), nullable=True)
        )
        batch.add_column(
            sa.Column("last_verified_at", sa.DateTime(timezone=True), nullable=True)
        )
        batch.add_column(
            sa.Column("verification_count", sa.Integer(), nullable=False, server_default="0")
        )
        batch.drop_constraint("ck_backups_verification_status", type_="check")
        batch.create_check_constraint(
            "ck_backups_verification_status", sa.text(NEW_VERIFICATION_CHECK)
        )

    with op.batch_alter_table("jobs", copy_from=_jobs_table_0002(), recreate="always") as batch:
        batch.add_column(sa.Column("verification_id", sa.String(length=64), nullable=True))
        batch.alter_column(
            "stage", existing_type=sa.String(length=40), type_=sa.String(length=50)
        )
        batch.create_foreign_key(
            "fk_jobs_verification_id",
            "verification_runs",
            ["verification_id"],
            ["verification_id"],
            ondelete="RESTRICT",
        )
    op.create_index("ix_jobs_verification_id", "jobs", ["verification_id"], unique=False)

    with op.batch_alter_table("job_logs") as batch:
        batch.alter_column(
            "stage", existing_type=sa.String(length=40), type_=sa.String(length=50)
        )


def downgrade() -> None:
    # Backups verified under 0003 cannot be represented by the 0002 CHECK
    # constraint, so reset them to UNTESTED rather than leave rows that
    # violate the restored constraint.
    op.execute(
        "UPDATE backups SET verification_status = 'UNTESTED' "
        "WHERE verification_status <> 'UNTESTED'"
    )

    with op.batch_alter_table("job_logs") as batch:
        batch.alter_column(
            "stage", existing_type=sa.String(length=50), type_=sa.String(length=40)
        )

    op.drop_index("ix_jobs_verification_id", table_name="jobs")
    with op.batch_alter_table("jobs") as batch:
        batch.drop_constraint("fk_jobs_verification_id", type_="foreignkey")
        batch.drop_column("verification_id")
        batch.alter_column(
            "stage", existing_type=sa.String(length=50), type_=sa.String(length=40)
        )

    with op.batch_alter_table("backups") as batch:
        batch.drop_constraint("ck_backups_verification_status", type_="check")
        batch.create_check_constraint(
            "ck_backups_verification_status", sa.text(OLD_VERIFICATION_CHECK)
        )
        batch.drop_column("verification_count")
        batch.drop_column("last_verified_at")
        batch.drop_column("last_verification_at")
        batch.drop_column("last_verification_id")

    op.drop_index("ix_verification_checks_verification_id", table_name="verification_checks")
    op.drop_table("verification_checks")
    for name in (
        "ix_verification_runs_queued_at",
        "ix_verification_runs_status",
        "ix_verification_runs_application_id",
        "ix_verification_runs_backup_id",
    ):
        op.drop_index(name, table_name="verification_runs")
    op.drop_table("verification_runs")
