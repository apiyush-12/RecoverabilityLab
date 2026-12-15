"""Control plane models for research dataset generation (Phase 4).

These tables record *how* a dataset was produced, not the dataset itself.
Nothing here is a training label: labels are derived from the Phase 3
verification evidence that already lives in ``verification_runs``, and a
scenario's ``expected_outcome`` is an assertion about the experiment, kept
deliberately separate from the ``actual_outcome`` that was observed.

Keeping those two columns apart is the point. If an injected fault does not
produce the failure it was supposed to produce, that disagreement is a
research finding worth investigating, and overwriting one with the other
would destroy it.
"""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base
from app.models.enums import (
    RESEARCH_RUN_PENDING,
    RESEARCH_SCENARIO_PENDING,
)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class ResearchRun(Base):
    """One execution of the dataset-generation pipeline.

    A run is resumable: its configuration and seed are persisted, and each
    scenario carries its own status, so an interrupted run can continue
    without regenerating what already completed.
    """

    __tablename__ = "research_runs"

    research_run_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    config_name: Mapped[str] = mapped_column(String(100), nullable=False)
    # The full validated configuration, stored verbatim as JSON text so a run
    # can be reproduced exactly even after the config file on disk changes.
    configuration: Mapped[str] = mapped_column(Text, nullable=False)
    seed: Mapped[int] = mapped_column(Integer, nullable=False)

    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default=RESEARCH_RUN_PENDING
    )
    stage: Mapped[str | None] = mapped_column(String(60), nullable=True)

    total_scenarios: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    completed_scenarios: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    excluded_scenarios: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    error_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # Measured, not estimated. NULL until something has actually been stored.
    generated_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)

    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    duration_seconds: Mapped[float | None] = mapped_column(Float, nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )

    scenarios: Mapped[list["ResearchScenario"]] = relationship(
        back_populates="run",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="ResearchScenario.sequence",
    )

    __table_args__ = (
        CheckConstraint(
            "status IN ('PENDING', 'RUNNING', 'COMPLETED', 'FAILED', 'INTERRUPTED', "
            "'CANCELLED')",
            name="ck_research_runs_status",
        ),
        CheckConstraint("seed >= 0", name="ck_research_runs_seed_non_negative"),
        Index("ix_research_runs_status", "status"),
        Index("ix_research_runs_created_at", "created_at"),
    )


class ResearchScenario(Base):
    """One generated workload, one fault (or none), one verification.

    ``workload_group_id`` is the unit of statistical independence. Scenarios
    derived from the same generated workload share it, and the dataset
    splitter keeps a group entirely within one split so a corrupted variant
    can never appear in testing while its source appears in training.
    """

    __tablename__ = "research_scenarios"

    scenario_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    research_run_id: Mapped[str] = mapped_column(
        ForeignKey("research_runs.research_run_id", ondelete="CASCADE"), nullable=False
    )
    sequence: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    workload_group_id: Mapped[str] = mapped_column(String(64), nullable=False)
    workload_profile: Mapped[str] = mapped_column(String(20), nullable=False)
    scenario_type: Mapped[str] = mapped_column(String(40), nullable=False)
    fault_severity: Mapped[str] = mapped_column(String(20), nullable=False, default="NONE")
    generation_seed: Mapped[int] = mapped_column(Integer, nullable=False)

    # Populated as the scenario progresses. All nullable: a scenario that
    # fails before a backup exists must still be recorded.
    application_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    backup_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    verification_id: Mapped[str | None] = mapped_column(String(64), nullable=True)

    # What the injected fault was supposed to produce. An assertion about the
    # experiment, never a training label.
    expected_outcome: Mapped[str] = mapped_column(String(20), nullable=False)
    # What the verification actually reported. NULL until it finished.
    actual_outcome: Mapped[str | None] = mapped_column(String(20), nullable=True)
    outcome_matched_expectation: Mapped[bool | None] = mapped_column(nullable=True)

    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default=RESEARCH_SCENARIO_PENDING
    )
    # Why this scenario contributes no training row. NULL means it does.
    exclusion_reason: Mapped[str | None] = mapped_column(String(60), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    run: Mapped[ResearchRun] = relationship(back_populates="scenarios")

    __table_args__ = (
        CheckConstraint(
            "status IN ('PENDING', 'GENERATING', 'BACKING_UP', 'VERIFYING', 'COMPLETED', "
            "'FAILED', 'SKIPPED', 'INTERRUPTED')",
            name="ck_research_scenarios_status",
        ),
        CheckConstraint(
            "fault_severity IN ('NONE', 'LOW', 'MEDIUM', 'HIGH')",
            name="ck_research_scenarios_fault_severity",
        ),
        Index("ix_research_scenarios_run", "research_run_id"),
        Index("ix_research_scenarios_group", "workload_group_id"),
        Index("ix_research_scenarios_backup_id", "backup_id"),
        Index("ix_research_scenarios_status", "status"),
    )


class FeatureSnapshot(Base):
    """Pre-verification features, frozen before the answer was known.

    ``captured_at`` must precede the verification's ``started_at``. That
    ordering is what makes the dataset honest: a feature computed after the
    outcome was observed could encode the outcome, and no amount of column
    filtering afterwards would undo it.

    The features themselves are stored as a JSON document rather than as
    columns, because the feature set is expected to change between schema
    versions and a versioned document keeps old snapshots readable.
    """

    __tablename__ = "feature_snapshots"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    backup_id: Mapped[str] = mapped_column(String(64), nullable=False)
    scenario_id: Mapped[str | None] = mapped_column(
        ForeignKey("research_scenarios.scenario_id", ondelete="SET NULL"), nullable=True
    )
    # Which verification this snapshot was captured for. Set when the
    # verification is requested, so the pairing is unambiguous even if the
    # backup is later verified again.
    verification_id: Mapped[str | None] = mapped_column(String(64), nullable=True)

    feature_schema_version: Mapped[str] = mapped_column(String(20), nullable=False)
    captured_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )
    # JSON object: feature name -> value (or null for a documented unknown).
    features: Mapped[str] = mapped_column(Text, nullable=False)
    # JSON object recording how the historical features were bounded.
    provenance: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Deterministic rule-based checks that prove a failure without restoring.
    # Kept outside the predictor matrix so a future experiment can compare
    # against them rather than take credit for them.
    deterministic_findings: Mapped[str | None] = mapped_column(Text, nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )

    __table_args__ = (
        UniqueConstraint(
            "backup_id", "verification_id", name="uq_feature_snapshots_backup_verification"
        ),
        Index("ix_feature_snapshots_backup_id", "backup_id"),
        Index("ix_feature_snapshots_scenario_id", "scenario_id"),
    )


class DatasetVersion(Base):
    """One exported, versioned dataset.

    Row counts here are counted from the exported files, never predicted.
    """

    __tablename__ = "dataset_versions"

    dataset_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    dataset_name: Mapped[str] = mapped_column(String(100), nullable=False)
    dataset_version: Mapped[str] = mapped_column(String(40), nullable=False)
    feature_schema_version: Mapped[str] = mapped_column(String(20), nullable=False)
    # JSON array of research_run_id values that contributed rows.
    source_research_runs: Mapped[str] = mapped_column(Text, nullable=False)

    row_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    excluded_row_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    healthy_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    failed_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    feature_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    group_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    # Relative to the configured research data directory; never an absolute
    # path supplied by a caller, so the download endpoint cannot be pointed
    # at an arbitrary file.
    export_location: Mapped[str] = mapped_column(String(300), nullable=False)
    # SHA-256 over the exported feature matrix, so a dataset can be shown to
    # be the same one a later experiment trained on.
    checksum: Mapped[str | None] = mapped_column(String(64), nullable=True)

    split_seed: Mapped[int | None] = mapped_column(Integer, nullable=True)
    train_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    validation_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    test_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    holdout_count: Mapped[int | None] = mapped_column(Integer, nullable=True)

    # JSON quality report, including the warnings. Stored alongside the
    # dataset so weaknesses travel with it instead of being lost.
    quality_report: Mapped[str | None] = mapped_column(Text, nullable=True)
    quality_status: Mapped[str] = mapped_column(String(20), nullable=False, default="UNKNOWN")

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )

    __table_args__ = (
        UniqueConstraint(
            "dataset_name", "dataset_version", name="uq_dataset_versions_name_version"
        ),
        CheckConstraint(
            "quality_status IN ('UNKNOWN', 'OK', 'WARNING', 'UNUSABLE')",
            name="ck_dataset_versions_quality_status",
        ),
        Index("ix_dataset_versions_created_at", "created_at"),
    )
