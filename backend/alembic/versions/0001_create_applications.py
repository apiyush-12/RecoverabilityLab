"""Create the applications table.

Revision ID: 0001
Revises:
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "applications",
        sa.Column("application_id", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("environment", sa.String(length=20), nullable=False),
        sa.Column("criticality", sa.String(length=20), nullable=False),
        sa.Column("database_type", sa.String(length=30), nullable=False),
        sa.Column("database_connection_ref", sa.String(length=64), nullable=False),
        sa.Column("storage_type", sa.String(length=30), nullable=False),
        sa.Column("storage_connection_ref", sa.String(length=64), nullable=False),
        sa.Column("storage_bucket", sa.String(length=200), nullable=False),
        sa.Column("health_check_ref", sa.String(length=128), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("application_id"),
    )
    op.create_index("ix_applications_name", "applications", ["name"])
    op.create_index("ix_applications_environment", "applications", ["environment"])


def downgrade() -> None:
    op.drop_index("ix_applications_environment", table_name="applications")
    op.drop_index("ix_applications_name", table_name="applications")
    op.drop_table("applications")
