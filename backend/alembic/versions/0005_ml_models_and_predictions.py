"""Add the ML model registry and the prediction log.

Revision ID: 0005
Revises: 0004

Purely additive: two new tables and nothing else. No existing table is
altered, so no batch rebuild is required and none of the Phase 2, 3 or 4
indexes can be disturbed by this revision.

In particular, nothing is added to ``backups``. A predicted risk is not a
verification result, and giving the backup record a risk column would make
the two look interchangeable in every query that touched it.

``downgrade()`` drops both tables but deliberately leaves model artifacts on
disk. Deleting a trained model because a schema moved backwards would
destroy evidence that a migration has no business destroying.
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None

MODEL_STATUS_CHECK = (
    "status IN ('TRAINING', 'READY', 'FAILED', 'ACTIVE', 'ARCHIVED')"
)
MODEL_ORIGIN_CHECK = "origin IN ('RESEARCH', 'FIXTURE')"
CALIBRATION_CHECK = "calibration_method IN ('NONE', 'SIGMOID', 'ISOTONIC')"
PREDICTION_STATUS_CHECK = (
    "prediction_status IN ('AVAILABLE', 'INSUFFICIENT_DATA', 'MODEL_UNAVAILABLE', "
    "'INCOMPATIBLE_FEATURE_SCHEMA', 'INFERENCE_ERROR')"
)
RISK_LEVEL_CHECK = "risk_level IN ('LOW', 'MEDIUM', 'HIGH', 'CRITICAL', 'UNKNOWN')"
PROBABILITY_CHECK = (
    "failure_probability IS NULL OR "
    "(failure_probability >= 0.0 AND failure_probability <= 1.0)"
)
UNCERTAINTY_CHECK = (
    "uncertainty_score IS NULL OR "
    "(uncertainty_score >= 0.0 AND uncertainty_score <= 1.0)"
)


def upgrade() -> None:
    op.create_table(
        "ml_models",
        sa.Column("model_id", sa.String(length=64), nullable=False),
        sa.Column("model_name", sa.String(length=120), nullable=False),
        sa.Column("model_type", sa.String(length=40), nullable=False),
        sa.Column("model_version", sa.String(length=40), nullable=False),
        sa.Column("dataset_version", sa.String(length=40), nullable=False),
        sa.Column("dataset_checksum", sa.String(length=64), nullable=True),
        sa.Column("feature_schema_version", sa.String(length=20), nullable=False),
        sa.Column(
            "origin", sa.String(length=20), nullable=False, server_default="RESEARCH"
        ),
        sa.Column(
            "training_configuration", sa.Text(), nullable=False, server_default="{}"
        ),
        sa.Column("software_versions", sa.Text(), nullable=True),
        sa.Column("random_seed", sa.Integer(), nullable=True),
        sa.Column(
            "training_sample_count", sa.Integer(), nullable=False, server_default="0"
        ),
        sa.Column(
            "validation_sample_count", sa.Integer(), nullable=False, server_default="0"
        ),
        sa.Column("test_sample_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "training_group_count", sa.Integer(), nullable=False, server_default="0"
        ),
        sa.Column(
            "positive_sample_count", sa.Integer(), nullable=False, server_default="0"
        ),
        sa.Column("validation_metrics", sa.Text(), nullable=True),
        sa.Column("test_metrics", sa.Text(), nullable=True),
        sa.Column("calibration_metrics", sa.Text(), nullable=True),
        sa.Column("uncertainty_metrics", sa.Text(), nullable=True),
        sa.Column("feature_importance", sa.Text(), nullable=True),
        sa.Column("selection_rationale", sa.Text(), nullable=True),
        sa.Column(
            "calibration_method", sa.String(length=20), nullable=False, server_default="NONE"
        ),
        sa.Column(
            "uncertainty_method", sa.String(length=40), nullable=False, server_default="NONE"
        ),
        sa.Column("artifact_location", sa.String(length=300), nullable=False),
        sa.Column("artifact_checksum", sa.String(length=64), nullable=True),
        sa.Column("artifact_bytes", sa.Integer(), nullable=True),
        sa.Column("training_duration_seconds", sa.Float(), nullable=True),
        sa.Column(
            "status", sa.String(length=20), nullable=False, server_default="TRAINING"
        ),
        sa.Column(
            "is_active", sa.Boolean(), nullable=False, server_default=sa.text("0")
        ),
        sa.Column("activated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("model_id"),
        sa.UniqueConstraint("model_name", "model_version", name="uq_ml_models_name_version"),
        sa.CheckConstraint(MODEL_STATUS_CHECK, name="ck_ml_models_status"),
        sa.CheckConstraint(MODEL_ORIGIN_CHECK, name="ck_ml_models_origin"),
        sa.CheckConstraint(CALIBRATION_CHECK, name="ck_ml_models_calibration"),
    )
    op.create_index("ix_ml_models_status", "ml_models", ["status"])
    op.create_index("ix_ml_models_dataset_version", "ml_models", ["dataset_version"])
    op.create_index("ix_ml_models_created_at", "ml_models", ["created_at"])

    op.create_table(
        "ml_predictions",
        sa.Column("prediction_id", sa.String(length=64), nullable=False),
        sa.Column("backup_id", sa.String(length=64), nullable=False),
        sa.Column("application_id", sa.String(length=64), nullable=False),
        sa.Column("model_id", sa.String(length=64), nullable=True),
        sa.Column("model_version", sa.String(length=80), nullable=True),
        sa.Column("feature_schema_version", sa.String(length=20), nullable=True),
        sa.Column("feature_snapshot_id", sa.Integer(), nullable=True),
        sa.Column("failure_probability", sa.Float(), nullable=True),
        sa.Column("uncertainty_score", sa.Float(), nullable=True),
        sa.Column("ensemble_std", sa.Float(), nullable=True),
        sa.Column("ensemble_mean", sa.Float(), nullable=True),
        sa.Column(
            "risk_level", sa.String(length=20), nullable=False, server_default="UNKNOWN"
        ),
        sa.Column(
            "prediction_status",
            sa.String(length=40),
            nullable=False,
            server_default="AVAILABLE",
        ),
        sa.Column("status_detail", sa.Text(), nullable=True),
        sa.Column("input_quality_flags", sa.Text(), nullable=True),
        sa.Column("risk_indicators", sa.Text(), nullable=True),
        sa.Column("inference_duration_ms", sa.Float(), nullable=True),
        sa.Column("predicted_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("prediction_id"),
        sa.ForeignKeyConstraint(
            ["backup_id"], ["backups.backup_id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["model_id"], ["ml_models.model_id"], ondelete="SET NULL"
        ),
        sa.CheckConstraint(PREDICTION_STATUS_CHECK, name="ck_ml_predictions_status"),
        sa.CheckConstraint(RISK_LEVEL_CHECK, name="ck_ml_predictions_risk_level"),
        sa.CheckConstraint(PROBABILITY_CHECK, name="ck_ml_predictions_probability"),
        sa.CheckConstraint(UNCERTAINTY_CHECK, name="ck_ml_predictions_uncertainty"),
    )
    op.create_index("ix_ml_predictions_backup_id", "ml_predictions", ["backup_id"])
    op.create_index(
        "ix_ml_predictions_application_id", "ml_predictions", ["application_id"]
    )
    op.create_index("ix_ml_predictions_predicted_at", "ml_predictions", ["predicted_at"])
    op.create_index("ix_ml_predictions_model_id", "ml_predictions", ["model_id"])


def downgrade() -> None:
    # Child first: predictions reference models.
    op.drop_index("ix_ml_predictions_model_id", table_name="ml_predictions")
    op.drop_index("ix_ml_predictions_predicted_at", table_name="ml_predictions")
    op.drop_index("ix_ml_predictions_application_id", table_name="ml_predictions")
    op.drop_index("ix_ml_predictions_backup_id", table_name="ml_predictions")
    op.drop_table("ml_predictions")

    op.drop_index("ix_ml_models_created_at", table_name="ml_models")
    op.drop_index("ix_ml_models_dataset_version", table_name="ml_models")
    op.drop_index("ix_ml_models_status", table_name="ml_models")
    op.drop_table("ml_models")
    # Model artifacts on disk are deliberately left in place.
