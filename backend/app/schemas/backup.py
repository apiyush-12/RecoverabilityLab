"""Request/response schemas for backups, policies and jobs."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

BackupStatus = Literal["QUEUED", "RUNNING", "COMPLETED", "FAILED"]
BackupType = Literal["FULL"]
TriggerType = Literal["MANUAL", "SCHEDULED"]
# Recovery readiness of a backup. Phase 3 widened this beyond UNTESTED.
# INCONCLUSIVE means the verification lab failed, not that the backup is bad.
VerificationStatus = Literal[
    "UNTESTED", "VERIFYING", "VERIFIED", "VERIFICATION_FAILED", "INCONCLUSIVE"
]
JobState = Literal["QUEUED", "RUNNING", "SUCCEEDED", "FAILED", "INTERRUPTED"]
Severity = Literal["INFO", "WARNING", "ERROR"]


class BackupOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    backup_id: str
    application_id: str
    backup_type: BackupType
    trigger_type: TriggerType
    status: BackupStatus
    verification_status: VerificationStatus
    consistency_mode: str
    backup_method: str

    repository_bucket: str
    repository_prefix: str
    manifest_location: str | None

    database_size_bytes: int | None
    database_sha256: str | None
    object_storage_size_bytes: int | None
    total_size_bytes: int | None
    file_count: int
    warning_count: int

    # NULL means there was no previous completed backup to compare against.
    previous_backup_id: str | None
    size_change_bytes: int | None
    size_change_ratio: float | None
    file_count_change: int | None

    database_type: str
    application_criticality: str
    application_schema_version: str | None
    database_server_version: str | None

    started_at: datetime | None
    completed_at: datetime | None
    duration_seconds: float | None
    error_message: str | None
    created_at: datetime

    # Latest verification only. The full history is at
    # /backups/{id}/verifications and is never overwritten.
    last_verification_id: str | None = None
    last_verification_at: datetime | None = None
    last_verified_at: datetime | None = None
    verification_count: int = 0


class BackupListItem(BackupOut):
    """Backup plus the application name, so the table needs one request."""

    application_name: str | None = None


class BackupCreateRequest(BaseModel):
    """Phase 2 supports full backups only; the field documents the intent."""

    backup_type: BackupType = "FULL"


class BackupAccepted(BaseModel):
    """202 response: the capture runs in the background."""

    backup_id: str
    job_id: str
    application_id: str
    status: BackupStatus
    trigger_type: TriggerType
    message: str


class JobLogOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    job_id: str
    backup_id: str | None
    stage: str
    severity: Severity
    message: str
    created_at: datetime


class JobOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    job_id: str
    job_type: str
    application_id: str
    backup_id: str | None
    state: JobState
    stage: str
    trigger_type: TriggerType
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    heartbeat_at: datetime | None
    error_message: str | None


class JobDetailOut(JobOut):
    logs: list[JobLogOut] = Field(default_factory=list)


class BackupPolicyBase(BaseModel):
    enabled: bool = False
    schedule_interval_minutes: int = Field(60, ge=5, le=10080)
    retention_days: int = Field(30, ge=1, le=3650)
    rpo_minutes: int = Field(60, ge=1, le=10080)
    rto_minutes: int = Field(30, ge=1, le=10080)


class BackupPolicyUpdate(BackupPolicyBase):
    """Full replacement of the policy (PUT semantics)."""


class BackupPolicyOut(BackupPolicyBase):
    model_config = ConfigDict(from_attributes=True)

    application_id: str
    created_at: datetime
    updated_at: datetime
    # Retention is stored and displayed only. Phase 2 performs no destructive
    # retention cleanup.
    retention_enforced: bool = False


class ManifestOut(BaseModel):
    backup_id: str
    manifest_location: str
    manifest: dict[str, Any]
    checksums: dict[str, Any] | None = None


class BackupStatisticsOut(BaseModel):
    total_backups: int
    completed_backups: int
    failed_backups: int
    running_backups: int
    queued_backups: int
    active_jobs: int
    total_backup_size_bytes: int
    latest_backup_at: datetime | None
    latest_backup_id: str | None
    # Verification arrives in Phase 3; until then nothing is verified.
    verified_backups: int
    untested_backups: int
