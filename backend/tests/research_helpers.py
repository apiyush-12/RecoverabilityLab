"""Shared builders for the Phase 4 research tests.

These helpers create small, disposable control plane records. They are test
fixtures only: they are not research data and never become part of an exported
research dataset.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy.orm import Session

from app.models import Application, Backup, ResearchRun, ResearchScenario, VerificationRun
from app.models.enums import (
    EXPECTED_PASSED,
    RESEARCH_RUN_COMPLETED,
    RESEARCH_SCENARIO_COMPLETED,
    SCENARIO_HEALTHY,
    VERIFICATION_PASSED,
    WORKLOAD_SMALL,
)

BASE_TIME = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)


def minutes(count: float) -> timedelta:
    return timedelta(minutes=count)


def make_application(
    session: Session,
    application_id: str = "research-workload",
    *,
    criticality: str = "medium",
    commit: bool = True,
) -> Application:
    application = session.get(Application, application_id)
    if application is not None:
        return application
    application = Application(
        application_id=application_id,
        name=f"Fixture {application_id}",
        description="Disposable synthetic workload used by unit tests",
        environment="development",
        criticality=criticality,
        database_type="postgresql",
        database_connection_ref="research_postgres",
        storage_type="s3_compatible",
        storage_connection_ref="research_s3",
        storage_bucket="research-invoices",
        health_check_ref="research_app_health",
    )
    session.add(application)
    if commit:
        session.commit()
    return application


def make_backup(
    session: Session,
    backup_id: str,
    *,
    application_id: str = "research-workload",
    status: str = "COMPLETED",
    started_at: datetime | None = None,
    completed_at: datetime | None = None,
    commit: bool = True,
    **overrides: Any,
) -> Backup:
    started = started_at or BASE_TIME
    completed = completed_at or (started + minutes(2))
    values: dict[str, Any] = {
        "backup_id": backup_id,
        "application_id": application_id,
        "backup_type": "FULL",
        "trigger_type": "MANUAL",
        "status": status,
        "verification_status": "UNTESTED",
        "consistency_mode": "COORDINATED_WRITE_PAUSE",
        "backup_method": "pg_dump",
        "repository_bucket": "recoverability-backups",
        "repository_prefix": f"research/{application_id}/{backup_id}",
        "manifest_location": (
            f"s3://recoverability-backups/research/{application_id}/{backup_id}/manifest.json"
        ),
        "database_size_bytes": 4096,
        "database_sha256": "b" * 64,
        "object_storage_size_bytes": 8192,
        "total_size_bytes": 12288,
        "file_count": 12,
        "warning_count": 0,
        "database_type": "postgresql",
        "application_criticality": "medium",
        "started_at": started,
        "completed_at": completed,
        "duration_seconds": (completed - started).total_seconds(),
    }
    values.update(overrides)
    backup = Backup(**values)
    session.add(backup)
    if commit:
        session.commit()
    return backup


def make_verification(
    session: Session,
    verification_id: str,
    backup: Backup,
    *,
    status: str = VERIFICATION_PASSED,
    failure_category: str | None = None,
    queued_at: datetime | None = None,
    started_at: datetime | None = None,
    completed_at: datetime | None = None,
    commit: bool = True,
    **overrides: Any,
) -> VerificationRun:
    queued = queued_at or (BASE_TIME + minutes(10))
    started = started_at or (queued + minutes(1))
    completed = completed_at or (started + minutes(3))
    values: dict[str, Any] = {
        "verification_id": verification_id,
        "backup_id": backup.backup_id,
        "application_id": backup.application_id,
        "status": status,
        "stage": "COMPLETED",
        "trigger_type": "MANUAL",
        "failure_category": failure_category,
        "backup_readable": True,
        "restore_succeeded": status == VERIFICATION_PASSED,
        "application_recovered": status == VERIFICATION_PASSED,
        "checks_total": 10,
        "checks_passed": 10 if status == VERIFICATION_PASSED else 6,
        "checks_failed": 0 if status == VERIFICATION_PASSED else 4,
        "checks_errored": 0,
        "checks_skipped": 0,
        "queued_at": queued,
        "started_at": started,
        "completed_at": completed,
        "duration_seconds": (completed - started).total_seconds(),
    }
    values.update(overrides)
    run = VerificationRun(**values)
    session.add(run)
    if commit:
        session.commit()
    return run


def make_run(
    session: Session,
    research_run_id: str = "RR-0001",
    *,
    status: str = RESEARCH_RUN_COMPLETED,
    seed: int = 42,
    configuration: str = "{}",
    commit: bool = True,
    **overrides: Any,
) -> ResearchRun:
    values: dict[str, Any] = {
        "research_run_id": research_run_id,
        "name": "unit test run",
        "config_name": "unit",
        "configuration": configuration,
        "seed": seed,
        "status": status,
        "total_scenarios": 0,
    }
    values.update(overrides)
    run = ResearchRun(**values)
    session.add(run)
    if commit:
        session.commit()
    return run


def make_scenario(
    session: Session,
    scenario_id: str,
    *,
    research_run_id: str = "RR-0001",
    sequence: int = 0,
    workload_group_id: str = "G-001",
    workload_profile: str = WORKLOAD_SMALL,
    scenario_type: str = SCENARIO_HEALTHY,
    fault_severity: str = "NONE",
    generation_seed: int = 1,
    expected_outcome: str = EXPECTED_PASSED,
    status: str = RESEARCH_SCENARIO_COMPLETED,
    backup_id: str | None = None,
    commit: bool = True,
    **overrides: Any,
) -> ResearchScenario:
    values: dict[str, Any] = {
        "scenario_id": scenario_id,
        "research_run_id": research_run_id,
        "sequence": sequence,
        "workload_group_id": workload_group_id,
        "workload_profile": workload_profile,
        "scenario_type": scenario_type,
        "fault_severity": fault_severity,
        "generation_seed": generation_seed,
        "expected_outcome": expected_outcome,
        "status": status,
        "backup_id": backup_id,
        "application_id": "research-workload",
    }
    values.update(overrides)
    scenario = ResearchScenario(**values)
    session.add(scenario)
    if commit:
        session.commit()
    return scenario


def manifest_for(backup: Backup, *, file_count: int = 12) -> dict[str, Any]:
    """A minimal manifest document shaped like the Phase 2 output."""
    return {
        "manifest_version": 1,
        "backup_id": backup.backup_id,
        "application_id": backup.application_id,
        "artifacts": [
            {
                "name": "database/dump.pgdump",
                "size_bytes": backup.database_size_bytes or 0,
                "sha256": "c" * 64,
            },
            {
                "name": "objects/objects.json",
                "size_bytes": 512,
                "sha256": "d" * 64,
            },
        ],
        "object_count": file_count,
        "warnings": [],
    }
