"""Control plane models for recovery verification (Phase 3).

A backup having been *created* and a backup having been *proven restorable*
are different claims. Phase 2 could only record the first. These tables record
the second, with enough per-check evidence that a verdict can be audited rather
than trusted.

Every run is kept. ``Backup.verification_status`` holds only the latest result;
history is never overwritten, because a backup that verified yesterday and
fails today is exactly the signal this project exists to surface.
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
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base
from app.models.enums import CHECK_PASSED, VERIFICATION_QUEUED, VSTAGE_QUEUED


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class VerificationRun(Base):
    """One attempt to restore a backup into the isolated lab and validate it.

    ``status`` separates three outcomes that are routinely conflated:

    * ``PASSED``/``FAILED`` are statements about the **backup**.
    * ``ERROR`` is a statement about the **verification lab** — the recovery
      database was down, the worker was unreachable, a timeout elapsed. An
      ERROR must never be read as evidence that the backup is bad.
    * ``INTERRUPTED`` means the control plane restarted mid-run and cannot say
      what happened.
    """

    __tablename__ = "verification_runs"

    verification_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    backup_id: Mapped[str] = mapped_column(
        ForeignKey("backups.backup_id", ondelete="RESTRICT"), nullable=False
    )
    application_id: Mapped[str] = mapped_column(
        ForeignKey("applications.application_id", ondelete="RESTRICT"), nullable=False
    )

    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default=VERIFICATION_QUEUED
    )
    stage: Mapped[str] = mapped_column(String(50), nullable=False, default=VSTAGE_QUEUED)
    trigger_type: Mapped[str] = mapped_column(String(20), nullable=False, default="MANUAL")

    # Single machine-readable reason for the verdict. NULL on success.
    # Categories beginning with INFRA_ mean the lab failed, not the backup.
    failure_category: Mapped[str | None] = mapped_column(String(60), nullable=True)
    failure_summary: Mapped[str | None] = mapped_column(Text, nullable=True)

    # The three separately reportable success questions.
    backup_readable: Mapped[bool | None] = mapped_column(nullable=True)
    restore_succeeded: Mapped[bool | None] = mapped_column(nullable=True)
    application_recovered: Mapped[bool | None] = mapped_column(nullable=True)

    checks_total: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    checks_passed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    checks_failed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    checks_errored: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    checks_skipped: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    # Restoration measurements, used later as recovery-time evidence.
    rows_restored: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    objects_restored: Mapped[int | None] = mapped_column(Integer, nullable=True)
    bytes_restored: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    database_restore_seconds: Mapped[float | None] = mapped_column(Float, nullable=True)
    object_restore_seconds: Mapped[float | None] = mapped_column(Float, nullable=True)
    validation_seconds: Mapped[float | None] = mapped_column(Float, nullable=True)
    # Wall-clock time from start to a usable restored application: the
    # measured recovery time, as opposed to the RTO *target* in the policy.
    recovery_time_seconds: Mapped[float | None] = mapped_column(Float, nullable=True)

    # Isolated resources owned by this run. Cleanup is scoped to exactly these
    # names, so it can never touch production or an unrelated run.
    recovery_database_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    recovery_bucket: Mapped[str | None] = mapped_column(String(200), nullable=True)
    recovery_prefix: Mapped[str | None] = mapped_column(String(300), nullable=True)
    cleanup_status: Mapped[str] = mapped_column(String(20), nullable=False, default="PENDING")
    # Recorded separately from the verdict: failing to tidy up the lab says
    # nothing about whether the backup restores.
    cleanup_error: Mapped[str | None] = mapped_column(Text, nullable=True)

    queued_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    duration_seconds: Mapped[float | None] = mapped_column(Float, nullable=True)

    checks: Mapped[list["VerificationCheck"]] = relationship(
        back_populates="run",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="VerificationCheck.sequence",
    )

    __table_args__ = (
        CheckConstraint(
            "status IN ('QUEUED', 'RUNNING', 'PASSED', 'FAILED', 'ERROR', 'INTERRUPTED')",
            name="ck_verification_runs_status",
        ),
        CheckConstraint(
            "trigger_type IN ('MANUAL', 'SCHEDULED')",
            name="ck_verification_runs_trigger_type",
        ),
        CheckConstraint(
            "cleanup_status IN ('PENDING', 'COMPLETED', 'PARTIAL', 'FAILED', 'SKIPPED')",
            name="ck_verification_runs_cleanup_status",
        ),
        Index("ix_verification_runs_backup_id", "backup_id"),
        Index("ix_verification_runs_application_id", "application_id"),
        Index("ix_verification_runs_status", "status"),
        Index("ix_verification_runs_queued_at", "queued_at"),
    )


class VerificationCheck(Base):
    """One piece of evidence inside a verification run.

    A check records what was tested, what was expected, what was actually
    observed, and how long it took. ``expected``/``actual`` are short
    human-readable strings so a report can show *why* a verdict was reached
    instead of only asserting it.
    """

    __tablename__ = "verification_checks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    verification_id: Mapped[str] = mapped_column(
        ForeignKey("verification_runs.verification_id", ondelete="CASCADE"), nullable=False
    )
    # Ordering within the run, independent of insert timing.
    sequence: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    check_type: Mapped[str] = mapped_column(String(40), nullable=False)
    # Validation level 1-5, kept numeric so reports can group without parsing.
    level: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default=CHECK_PASSED)

    expected: Mapped[str | None] = mapped_column(Text, nullable=True)
    actual: Mapped[str | None] = mapped_column(Text, nullable=True)
    detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    # How many individual items this check covered (objects, rows, invoices),
    # so "20 of 20 PDFs valid" can be reported rather than a bare PASSED.
    items_checked: Mapped[int | None] = mapped_column(Integer, nullable=True)
    items_failed: Mapped[int | None] = mapped_column(Integer, nullable=True)
    duration_seconds: Mapped[float | None] = mapped_column(Float, nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )

    run: Mapped[VerificationRun] = relationship(back_populates="checks")

    __table_args__ = (
        CheckConstraint(
            "status IN ('PASSED', 'FAILED', 'ERROR', 'SKIPPED')",
            name="ck_verification_checks_status",
        ),
        CheckConstraint("level BETWEEN 1 AND 5", name="ck_verification_checks_level"),
        Index("ix_verification_checks_verification_id", "verification_id"),
    )
