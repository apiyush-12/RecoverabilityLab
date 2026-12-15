"""Control plane models for backups, policies and jobs."""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import (
    BigInteger,
    Boolean,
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
    BACKUP_QUEUED,
    CONSISTENCY_COORDINATED,
    JOB_QUEUED,
    SEVERITY_INFO,
    STAGE_QUEUED,
    VERIFICATION_UNTESTED,
)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Backup(Base):
    """A single backup package and everything recorded about it.

    ``status`` describes whether the backup *was created*. ``verification_status``
    describes whether it has been *proven restorable* — a completely separate
    question, answered by the Phase 3 verification runs.

    The verification columns here hold only the **latest** result. The full
    history lives in ``verification_runs`` and is never overwritten.
    """

    __tablename__ = "backups"

    backup_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    application_id: Mapped[str] = mapped_column(
        ForeignKey("applications.application_id", ondelete="RESTRICT"), nullable=False
    )

    backup_type: Mapped[str] = mapped_column(String(20), nullable=False, default="FULL")
    trigger_type: Mapped[str] = mapped_column(String(20), nullable=False, default="MANUAL")
    status: Mapped[str] = mapped_column(String(20), nullable=False, default=BACKUP_QUEUED)
    verification_status: Mapped[str] = mapped_column(
        String(20), nullable=False, default=VERIFICATION_UNTESTED
    )
    consistency_mode: Mapped[str] = mapped_column(
        String(40), nullable=False, default=CONSISTENCY_COORDINATED
    )
    backup_method: Mapped[str] = mapped_column(String(40), nullable=False)

    repository_bucket: Mapped[str] = mapped_column(String(200), nullable=False)
    repository_prefix: Mapped[str] = mapped_column(String(500), nullable=False)
    manifest_location: Mapped[str | None] = mapped_column(String(600), nullable=True)

    database_size_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    database_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    object_storage_size_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    total_size_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    file_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    warning_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    # Comparison with the previous COMPLETED backup of the same application.
    # NULL means "no previous completed backup exists" — an explicitly
    # unavailable value, never a fabricated zero.
    size_change_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    size_change_ratio: Mapped[float | None] = mapped_column(Float, nullable=True)
    file_count_change: Mapped[int | None] = mapped_column(Integer, nullable=True)
    previous_backup_id: Mapped[str | None] = mapped_column(String(64), nullable=True)

    database_type: Mapped[str] = mapped_column(String(30), nullable=False)
    application_criticality: Mapped[str] = mapped_column(String(20), nullable=False)
    application_schema_version: Mapped[str | None] = mapped_column(String(100), nullable=True)
    database_server_version: Mapped[str | None] = mapped_column(String(100), nullable=True)

    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    duration_seconds: Mapped[float | None] = mapped_column(Float, nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )

    # Latest verification only; see verification_runs for the history.
    last_verification_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # When verification last *ran*, whatever the outcome.
    last_verification_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # When verification last *passed*. Stays set after a later failure, so the
    # report can say "verified on X, failed on Y" rather than losing the fact.
    last_verified_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    verification_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    jobs: Mapped[list["Job"]] = relationship(back_populates="backup")

    __table_args__ = (
        UniqueConstraint("repository_bucket", "repository_prefix", name="uq_backups_repo_location"),
        CheckConstraint(
            "status IN ('QUEUED', 'RUNNING', 'COMPLETED', 'FAILED')",
            name="ck_backups_status",
        ),
        CheckConstraint("backup_type IN ('FULL')", name="ck_backups_type"),
        CheckConstraint(
            "trigger_type IN ('MANUAL', 'SCHEDULED')", name="ck_backups_trigger_type"
        ),
        CheckConstraint(
            "verification_status IN ('UNTESTED', 'VERIFYING', 'VERIFIED', "
            "'VERIFICATION_FAILED', 'INCONCLUSIVE')",
            name="ck_backups_verification_status",
        ),
        Index("ix_backups_application_id", "application_id"),
        Index("ix_backups_status", "status"),
        Index("ix_backups_created_at", "created_at"),
    )


class BackupPolicy(Base):
    """Scheduled backup configuration for one application.

    ``rpo_minutes`` and ``rto_minutes`` are configured *targets*. Nothing in
    this system guarantees them.
    """

    __tablename__ = "backup_policies"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    application_id: Mapped[str] = mapped_column(
        ForeignKey("applications.application_id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    schedule_interval_minutes: Mapped[int] = mapped_column(Integer, nullable=False, default=60)
    retention_days: Mapped[int] = mapped_column(Integer, nullable=False, default=30)
    rpo_minutes: Mapped[int] = mapped_column(Integer, nullable=False, default=60)
    rto_minutes: Mapped[int] = mapped_column(Integer, nullable=False, default=30)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, onupdate=_utcnow
    )

    __table_args__ = (
        CheckConstraint(
            "schedule_interval_minutes >= 5", name="ck_policies_interval_minimum"
        ),
        CheckConstraint("retention_days >= 1", name="ck_policies_retention_minimum"),
        CheckConstraint("rpo_minutes >= 1", name="ck_policies_rpo_minimum"),
        CheckConstraint("rto_minutes >= 1", name="ck_policies_rto_minimum"),
    )


class Job(Base):
    """A durable, restart-aware unit of background work."""

    __tablename__ = "jobs"

    job_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    job_type: Mapped[str] = mapped_column(String(30), nullable=False)
    application_id: Mapped[str] = mapped_column(
        ForeignKey("applications.application_id", ondelete="RESTRICT"), nullable=False
    )
    backup_id: Mapped[str | None] = mapped_column(
        ForeignKey("backups.backup_id", ondelete="RESTRICT"), nullable=True
    )
    # Set for VERIFICATION jobs. Backup jobs leave this NULL.
    verification_id: Mapped[str | None] = mapped_column(
        ForeignKey("verification_runs.verification_id", ondelete="RESTRICT"), nullable=True
    )

    state: Mapped[str] = mapped_column(String(20), nullable=False, default=JOB_QUEUED)
    # Wide enough for the longest verification stage name.
    stage: Mapped[str] = mapped_column(String(50), nullable=False, default=STAGE_QUEUED)
    trigger_type: Mapped[str] = mapped_column(String(20), nullable=False, default="MANUAL")

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Identifies the process that claimed the job, so a restart can tell its
    # own abandoned work apart from work owned by a live worker.
    worker_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)

    backup: Mapped["Backup | None"] = relationship(back_populates="jobs")
    logs: Mapped[list["JobLog"]] = relationship(
        back_populates="job", cascade="all, delete-orphan", passive_deletes=True
    )

    __table_args__ = (
        CheckConstraint(
            "state IN ('QUEUED', 'RUNNING', 'SUCCEEDED', 'FAILED', 'INTERRUPTED')",
            name="ck_jobs_state",
        ),
        Index("ix_jobs_state", "state"),
        Index("ix_jobs_application_id", "application_id"),
        Index("ix_jobs_created_at", "created_at"),
        Index("ix_jobs_verification_id", "verification_id"),
    )


class JobLog(Base):
    """A timestamped, sanitized progress line for a job."""

    __tablename__ = "job_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    job_id: Mapped[str] = mapped_column(
        ForeignKey("jobs.job_id", ondelete="CASCADE"), nullable=False
    )
    backup_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    stage: Mapped[str] = mapped_column(String(50), nullable=False)
    severity: Mapped[str] = mapped_column(String(10), nullable=False, default=SEVERITY_INFO)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )

    job: Mapped[Job] = relationship(back_populates="logs")

    __table_args__ = (
        CheckConstraint("severity IN ('INFO', 'WARNING', 'ERROR')", name="ck_job_logs_severity"),
        Index("ix_job_logs_job_id", "job_id"),
    )
