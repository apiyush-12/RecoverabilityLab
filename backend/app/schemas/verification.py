"""Request/response schemas for recovery verification."""
from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

VerificationRunStatus = Literal[
    "QUEUED", "RUNNING", "PASSED", "FAILED", "ERROR", "INTERRUPTED"
]
CheckStatus = Literal["PASSED", "FAILED", "ERROR", "SKIPPED"]
TriggerType = Literal["MANUAL", "SCHEDULED"]
CleanupStatus = Literal["PENDING", "COMPLETED", "PARTIAL", "FAILED", "SKIPPED"]


class VerificationCheckOut(BaseModel):
    """One piece of evidence, with what was expected and what was observed."""

    model_config = ConfigDict(from_attributes=True)

    sequence: int
    check_type: str
    level: int
    name: str
    status: CheckStatus
    expected: str | None
    actual: str | None
    detail: str | None
    items_checked: int | None
    items_failed: int | None
    duration_seconds: float | None


class VerificationRunOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    verification_id: str
    backup_id: str
    application_id: str
    status: VerificationRunStatus
    stage: str
    trigger_type: TriggerType

    failure_category: str | None
    failure_summary: str | None

    # The three separately reportable questions. A backup can be readable and
    # restorable while the application still does not work on it.
    backup_readable: bool | None
    restore_succeeded: bool | None
    application_recovered: bool | None

    checks_total: int
    checks_passed: int
    checks_failed: int
    checks_errored: int
    checks_skipped: int

    rows_restored: int | None
    objects_restored: int | None
    bytes_restored: int | None
    database_restore_seconds: float | None
    object_restore_seconds: float | None
    validation_seconds: float | None
    recovery_time_seconds: float | None

    cleanup_status: CleanupStatus
    cleanup_error: str | None

    queued_at: datetime
    started_at: datetime | None
    completed_at: datetime | None
    duration_seconds: float | None


class VerificationRunListItem(VerificationRunOut):
    application_name: str | None = None


class VerificationAccepted(BaseModel):
    """Returned by the 202 that queues a verification."""

    verification_id: str
    backup_id: str
    job_id: str
    status: VerificationRunStatus


class LevelSummary(BaseModel):
    level: int
    name: str
    status: CheckStatus
    checks_total: int
    checks_passed: int
    checks_failed: int


class VerificationReportOut(BaseModel):
    """A verdict with its evidence attached.

    ``infrastructure_failure`` is surfaced explicitly so a reader is never
    left to infer whether a non-passing result says something about the
    backup or about the lab.
    """

    run: VerificationRunOut
    application_name: str | None
    backup_created_at: datetime | None
    verdict: VerificationRunStatus
    verdict_explanation: str
    infrastructure_failure: bool
    levels: list[LevelSummary]
    checks: list[VerificationCheckOut]
    failed_checks: list[VerificationCheckOut]


class VerificationStatisticsOut(BaseModel):
    backups_total: int
    backups_by_readiness: dict[str, int]
    runs_by_status: dict[str, int]
    runs_total: int
    verified_share: float | None
    untested_count: int
    average_recovery_time_seconds: float | None


class RecoveryEnvironmentOut(BaseModel):
    """Live readiness of the isolated recovery environment."""

    available: bool
    detail: str
    recovery_database: str | None = None
    recovery_storage: str | None = None
    active_runs: int | None = None
    capacity_available: bool | None = None


class VerificationCreateRequest(BaseModel):
    trigger_type: TriggerType = Field(default="MANUAL")
