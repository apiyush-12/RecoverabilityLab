"""Research run and scenario lifecycle in the control plane.

The control plane owns the research *metadata*: which runs exist, which
scenarios they contain, what each scenario achieved. It never generates a
workload or injects a fault -- that is the research runner's job, and the
runner holds no production credentials, so keeping the two apart is what
makes the separation real rather than nominal.

Resumption is the reason scenarios are persisted individually. A run that
stops halfway, for any reason, can be continued: scenarios already
COMPLETED are left alone, and anything caught mid-flight is reopened for
another attempt rather than silently counted as finished.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from rlab_shared.research_config import (
    ConfigError,
    ResearchConfig,
    estimate_storage_mb,
    parse_config,
    plan_scenarios,
)

from app.config import get_settings
from app.models import DatasetVersion, ResearchRun, ResearchScenario
from app.models.enums import (
    RESEARCH_RUN_ACTIVE_STATUSES,
    RESEARCH_RUN_CANCELLED,
    RESEARCH_RUN_COMPLETED,
    RESEARCH_RUN_FAILED,
    RESEARCH_RUN_INTERRUPTED,
    RESEARCH_RUN_PENDING,
    RESEARCH_RUN_RUNNING,
    RESEARCH_SCENARIO_ACTIVE_STATUSES,
    RESEARCH_SCENARIO_COMPLETED,
    RESEARCH_SCENARIO_FAILED,
    RESEARCH_SCENARIO_INTERRUPTED,
    RESEARCH_SCENARIO_PENDING,
    RESEARCH_SCENARIO_SKIPPED,
    RESEARCH_SCENARIO_STATUSES,
    SCENARIO_EXPECTED_OUTCOME,
)

logger = logging.getLogger("control_plane.research.service")


class ResearchDisabledError(RuntimeError):
    """Raised when research mode is not enabled in this deployment."""


class ResearchRequestError(RuntimeError):
    """Raised when a research request cannot be accepted."""


class ResearchConflictError(ResearchRequestError):
    """Raised when another research run is already in flight."""


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


def assert_research_enabled() -> None:
    """Refuse every research operation unless research mode is explicitly on.

    Off by default. A deployment that has not opted in cannot generate
    synthetic workloads, inject faults or create research resources, whatever
    an API caller asks for.
    """
    if not get_settings().research_mode_enabled:
        raise ResearchDisabledError(
            "research mode is disabled. Set RESEARCH_MODE_ENABLED=true and start "
            "the research profile before using the research framework."
        )


def hard_limits() -> dict[str, int]:
    settings = get_settings()
    return {
        "max_scenarios": settings.research_max_scenarios_per_run,
        "max_storage_mb": settings.research_max_storage_mb,
        "max_duration_minutes": settings.research_max_duration_minutes,
    }


def validate_configuration(payload: dict[str, Any]) -> ResearchConfig:
    try:
        return parse_config(payload, hard_limits=hard_limits())
    except ConfigError as exc:
        raise ResearchRequestError(str(exc)) from exc


# ---------------------------------------------------------------------------
# Creating a run
# ---------------------------------------------------------------------------


def _next_run_id(session: Session) -> str:
    count = session.execute(select(func.count()).select_from(ResearchRun)).scalar_one()
    return f"RR-{count + 1:04d}"


def active_run(session: Session) -> ResearchRun | None:
    return session.execute(
        select(ResearchRun)
        .where(ResearchRun.status.in_(RESEARCH_RUN_ACTIVE_STATUSES))
        .order_by(ResearchRun.created_at)
        .limit(1)
    ).scalar_one_or_none()


def create_run(session: Session, payload: dict[str, Any]) -> ResearchRun:
    """Create a run and its full scenario plan up front.

    The plan is materialised immediately rather than generated lazily, so
    ``GET /research/runs/{id}/scenarios`` shows the whole experiment from the
    start and a resumed run has an unambiguous list of what is left.
    """
    assert_research_enabled()
    config = validate_configuration(payload)

    existing = active_run(session)
    if existing is not None:
        raise ResearchConflictError(
            f"research run {existing.research_run_id} is already {existing.status}; "
            "the recovery environment serves one verification at a time, so runs "
            "do not overlap"
        )

    plan = plan_scenarios(config)
    run_id = _next_run_id(session)
    run = ResearchRun(
        research_run_id=run_id,
        name=f"{config.name} ({run_id})",
        config_name=config.name,
        configuration=config.to_json(),
        seed=config.seed,
        status=RESEARCH_RUN_PENDING,
        total_scenarios=len(plan),
    )
    session.add(run)

    for planned in plan:
        session.add(
            ResearchScenario(
                scenario_id=f"RS-{run_id.removeprefix('RR-')}-{planned.sequence:04d}",
                research_run_id=run_id,
                sequence=planned.sequence,
                workload_group_id=planned.workload_group_id,
                workload_profile=planned.workload_profile,
                scenario_type=planned.scenario_type,
                fault_severity=planned.fault_severity,
                generation_seed=planned.generation_seed,
                expected_outcome=SCENARIO_EXPECTED_OUTCOME[planned.scenario_type],
                status=RESEARCH_SCENARIO_PENDING,
                notes=json.dumps(
                    {
                        "regenerate_workload": planned.regenerate_workload,
                        "captures_required": planned.captures_required,
                    },
                    sort_keys=True,
                ),
            )
        )
    session.commit()
    session.refresh(run)
    logger.info(
        "Research run created",
        extra={
            "context": {
                "research_run_id": run_id,
                "scenarios": len(plan),
                "seed": config.seed,
                "estimated_storage_mb": estimate_storage_mb(plan),
            }
        },
    )
    return run


# ---------------------------------------------------------------------------
# Progressing a run
# ---------------------------------------------------------------------------


def start_run(session: Session, run: ResearchRun) -> ResearchRun:
    if run.status not in (RESEARCH_RUN_PENDING, RESEARCH_RUN_INTERRUPTED):
        raise ResearchRequestError(
            f"research run {run.research_run_id} is {run.status} and cannot be started"
        )
    run.status = RESEARCH_RUN_RUNNING
    run.started_at = run.started_at or _utcnow()
    run.error_message = None
    session.commit()
    session.refresh(run)
    return run


def next_pending_scenario(session: Session, run_id: str) -> ResearchScenario | None:
    """The next scenario to execute, in plan order.

    Anything left in an active state by an earlier attempt is picked up
    again, which is what makes a resumed run continue rather than restart.
    """
    return session.execute(
        select(ResearchScenario)
        .where(
            ResearchScenario.research_run_id == run_id,
            ResearchScenario.status.in_(RESEARCH_SCENARIO_ACTIVE_STATUSES),
        )
        .order_by(ResearchScenario.sequence)
        .limit(1)
    ).scalar_one_or_none()


def update_scenario(
    session: Session, scenario: ResearchScenario, **changes: Any
) -> ResearchScenario:
    """Apply a validated partial update to a scenario."""
    status = changes.get("status")
    if status is not None and status not in RESEARCH_SCENARIO_STATUSES:
        raise ResearchRequestError(f"unknown scenario status {status!r}")

    allowed = {
        "status",
        "application_id",
        "backup_id",
        "verification_id",
        "actual_outcome",
        "outcome_matched_expectation",
        "exclusion_reason",
        "error_message",
        "notes",
        "started_at",
        "completed_at",
    }
    unexpected = set(changes) - allowed
    if unexpected:
        raise ResearchRequestError(f"cannot update scenario fields {sorted(unexpected)}")

    for field, value in changes.items():
        setattr(scenario, field, value)

    if status in (
        RESEARCH_SCENARIO_COMPLETED,
        RESEARCH_SCENARIO_FAILED,
        RESEARCH_SCENARIO_SKIPPED,
    ):
        scenario.completed_at = scenario.completed_at or _utcnow()
    if (
        scenario.actual_outcome
        and scenario.outcome_matched_expectation is None
    ):
        scenario.outcome_matched_expectation = (
            scenario.actual_outcome == scenario.expected_outcome
        )
    session.commit()
    session.refresh(scenario)
    refresh_counters(session, scenario.research_run_id)
    return scenario


def refresh_counters(session: Session, run_id: str) -> ResearchRun | None:
    """Recount a run's progress from its scenarios.

    Derived rather than incremented, so a retried or resumed scenario cannot
    double-count and the displayed progress always matches the rows.
    """
    run = session.get(ResearchRun, run_id)
    if run is None:
        return None
    rows = session.execute(
        select(ResearchScenario.status, func.count())
        .where(ResearchScenario.research_run_id == run_id)
        .group_by(ResearchScenario.status)
    ).all()
    by_status = {status: count for status, count in rows}
    run.completed_scenarios = by_status.get(RESEARCH_SCENARIO_COMPLETED, 0)
    run.error_count = by_status.get(RESEARCH_SCENARIO_FAILED, 0)
    run.excluded_scenarios = session.execute(
        select(func.count())
        .select_from(ResearchScenario)
        .where(
            ResearchScenario.research_run_id == run_id,
            ResearchScenario.exclusion_reason.is_not(None),
        )
    ).scalar_one()
    session.commit()
    return run


def finish_run(
    session: Session,
    run: ResearchRun,
    *,
    status: str = RESEARCH_RUN_COMPLETED,
    error_message: str | None = None,
    generated_bytes: int | None = None,
) -> ResearchRun:
    refresh_counters(session, run.research_run_id)
    run = session.get(ResearchRun, run.research_run_id)
    now = _utcnow()
    run.status = status
    run.completed_at = now
    run.error_message = error_message
    if generated_bytes is not None:
        run.generated_bytes = generated_bytes
    started = _aware(run.started_at)
    if started is not None:
        run.duration_seconds = round((now - started).total_seconds(), 3)
    session.commit()
    session.refresh(run)
    logger.info(
        "Research run finished",
        extra={
            "context": {
                "research_run_id": run.research_run_id,
                "status": status,
                "completed_scenarios": run.completed_scenarios,
                "error_count": run.error_count,
            }
        },
    )
    return run


def cancel_run(session: Session, run: ResearchRun) -> ResearchRun:
    for scenario in pending_scenarios(session, run.research_run_id):
        scenario.status = RESEARCH_SCENARIO_SKIPPED
        scenario.exclusion_reason = "SCENARIO_NOT_COMPLETED"
        scenario.notes = "cancelled before execution"
        scenario.completed_at = _utcnow()
    session.commit()
    return finish_run(session, run, status=RESEARCH_RUN_CANCELLED)


def pending_scenarios(session: Session, run_id: str) -> list[ResearchScenario]:
    return list(
        session.execute(
            select(ResearchScenario)
            .where(
                ResearchScenario.research_run_id == run_id,
                ResearchScenario.status.in_(RESEARCH_SCENARIO_ACTIVE_STATUSES),
            )
            .order_by(ResearchScenario.sequence)
        ).scalars()
    )


# ---------------------------------------------------------------------------
# Restart recovery
# ---------------------------------------------------------------------------


def recover_interrupted_runs(session: Session) -> int:
    """Reopen runs a previous process left in flight.

    A run becomes INTERRUPTED and any scenario caught mid-execution becomes
    INTERRUPTED too -- not FAILED. The distinction matters: a scenario that
    was interrupted says nothing about the backup it was testing, and
    recording it as a failure would put a fabricated signal in the dataset.
    """
    stale = list(
        session.execute(
            select(ResearchRun).where(ResearchRun.status == RESEARCH_RUN_RUNNING)
        ).scalars()
    )
    for run in stale:
        run.status = RESEARCH_RUN_INTERRUPTED
        run.error_message = (
            "the control plane restarted while this research run was executing; "
            "resume it to continue from the next unfinished scenario"
        )
        for scenario in pending_scenarios(session, run.research_run_id):
            if scenario.status == RESEARCH_SCENARIO_PENDING:
                continue
            scenario.status = RESEARCH_SCENARIO_INTERRUPTED
            scenario.error_message = (
                "interrupted by a control plane restart; its outcome is unknown"
            )
    if stale:
        session.commit()
        for run in stale:
            refresh_counters(session, run.research_run_id)
        logger.warning(
            "Interrupted research runs recovered after restart",
            extra={"context": {"count": len(stale)}},
        )
    return len(stale)


def resume_run(session: Session, run: ResearchRun) -> ResearchRun:
    """Make an interrupted run executable again."""
    if run.status not in (RESEARCH_RUN_INTERRUPTED, RESEARCH_RUN_FAILED, RESEARCH_RUN_PENDING):
        raise ResearchRequestError(
            f"research run {run.research_run_id} is {run.status} and cannot be resumed"
        )
    reopened = 0
    for scenario in session.execute(
        select(ResearchScenario).where(
            ResearchScenario.research_run_id == run.research_run_id,
            ResearchScenario.status == RESEARCH_SCENARIO_INTERRUPTED,
        )
    ).scalars():
        scenario.status = RESEARCH_SCENARIO_PENDING
        scenario.error_message = None
        reopened += 1
    session.commit()
    run = start_run(session, run)
    logger.info(
        "Research run resumed",
        extra={
            "context": {"research_run_id": run.research_run_id, "reopened": reopened}
        },
    )
    return run


# ---------------------------------------------------------------------------
# Queries
# ---------------------------------------------------------------------------


def list_runs(session: Session, *, limit: int = 50, offset: int = 0) -> list[ResearchRun]:
    return list(
        session.execute(
            select(ResearchRun)
            .order_by(ResearchRun.created_at.desc(), ResearchRun.research_run_id.desc())
            .limit(min(max(limit, 1), 200))
            .offset(max(offset, 0))
        ).scalars()
    )


def get_run(session: Session, run_id: str) -> ResearchRun | None:
    return session.get(ResearchRun, run_id)


def list_scenarios(
    session: Session,
    run_id: str,
    *,
    status: str | None = None,
    limit: int = 500,
    offset: int = 0,
) -> list[ResearchScenario]:
    statement = select(ResearchScenario).where(ResearchScenario.research_run_id == run_id)
    if status:
        statement = statement.where(ResearchScenario.status == status)
    return list(
        session.execute(
            statement.order_by(ResearchScenario.sequence)
            .limit(min(max(limit, 1), 2000))
            .offset(max(offset, 0))
        ).scalars()
    )


def get_scenario(session: Session, scenario_id: str) -> ResearchScenario | None:
    return session.get(ResearchScenario, scenario_id)


def list_datasets(session: Session, *, limit: int = 50) -> list[DatasetVersion]:
    return list(
        session.execute(
            select(DatasetVersion)
            .order_by(DatasetVersion.created_at.desc())
            .limit(min(max(limit, 1), 200))
        ).scalars()
    )


def get_dataset(session: Session, dataset_id: str) -> DatasetVersion | None:
    return session.get(DatasetVersion, dataset_id)


def run_progress(session: Session, run: ResearchRun) -> dict[str, Any]:
    rows = session.execute(
        select(ResearchScenario.status, func.count())
        .where(ResearchScenario.research_run_id == run.research_run_id)
        .group_by(ResearchScenario.status)
    ).all()
    by_status = {status: count for status, count in rows}
    finished = sum(
        by_status.get(key, 0)
        for key in (
            RESEARCH_SCENARIO_COMPLETED,
            RESEARCH_SCENARIO_FAILED,
            RESEARCH_SCENARIO_SKIPPED,
        )
    )
    return {
        "scenarios_by_status": by_status,
        "finished_scenarios": finished,
        "progress_ratio": (
            round(finished / run.total_scenarios, 4) if run.total_scenarios else None
        ),
    }


def configuration_of(run: ResearchRun) -> dict[str, Any]:
    try:
        return json.loads(run.configuration)
    except (TypeError, ValueError):  # pragma: no cover - written as JSON
        return {}


__all__ = [
    "ResearchConflictError",
    "ResearchDisabledError",
    "ResearchRequestError",
    "active_run",
    "assert_research_enabled",
    "cancel_run",
    "configuration_of",
    "create_run",
    "finish_run",
    "get_dataset",
    "get_run",
    "get_scenario",
    "hard_limits",
    "list_datasets",
    "list_runs",
    "list_scenarios",
    "next_pending_scenario",
    "pending_scenarios",
    "recover_interrupted_runs",
    "refresh_counters",
    "resume_run",
    "run_progress",
    "start_run",
    "update_scenario",
    "validate_configuration",
]
