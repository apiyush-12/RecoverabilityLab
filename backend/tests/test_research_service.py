"""Research run lifecycle tests: the mode gate, state transitions, recovery."""
from __future__ import annotations

import json

import pytest

from app.config import get_settings
from app.models import ResearchScenario
from app.models.enums import (
    RESEARCH_RUN_CANCELLED,
    RESEARCH_RUN_COMPLETED,
    RESEARCH_RUN_INTERRUPTED,
    RESEARCH_RUN_PENDING,
    RESEARCH_RUN_RUNNING,
    RESEARCH_SCENARIO_COMPLETED,
    RESEARCH_SCENARIO_FAILED,
    RESEARCH_SCENARIO_INTERRUPTED,
    RESEARCH_SCENARIO_PENDING,
    RESEARCH_SCENARIO_SKIPPED,
    RESEARCH_SCENARIO_VERIFYING,
    VERIFICATION_PASSED,
)
from app.research import service
from tests.research_helpers import make_application

SMOKE_CONFIG = {
    "config_version": 1,
    "name": "unit",
    "seed": 42,
    "scenario_count": 8,
    "workload_group_count": 4,
    "workload_profiles": ["SMALL"],
    "scenario_distribution": {
        "HEALTHY": 3,
        "UNUSUAL_BUT_HEALTHY": 1,
        "MISSING_REFERENCED_OBJECT": 2,
        "CORRUPTED_BACKUP_ARTIFACT": 1,
        "VERIFICATION_INFRASTRUCTURE_ERROR": 1,
    },
    "max_concurrent_scenarios": 1,
    "cleanup_policy": "AFTER_EACH_SCENARIO",
    "limits": {
        "max_scenarios": 20,
        "max_storage_mb": 1024,
        "max_duration_minutes": 120,
        "scenario_timeout_seconds": 2400,
    },
}


@pytest.fixture()
def research_enabled(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "research_mode_enabled", True, raising=False)
    return settings


@pytest.fixture()
def run(db_session, research_enabled):
    make_application(db_session)
    return service.create_run(db_session, dict(SMOKE_CONFIG))


# ---------------------------------------------------------------------------
# The research-mode gate
# ---------------------------------------------------------------------------


def test_research_mode_is_off_by_default(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "research_mode_enabled", False, raising=False)

    with pytest.raises(service.ResearchDisabledError):
        service.assert_research_enabled()


def test_creating_a_run_with_research_mode_off_is_refused(db_session, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "research_mode_enabled", False, raising=False)

    with pytest.raises(service.ResearchDisabledError):
        service.create_run(db_session, dict(SMOKE_CONFIG))


# ---------------------------------------------------------------------------
# Creating a run
# ---------------------------------------------------------------------------


def test_create_run_materialises_the_whole_plan(db_session, run):
    scenarios = service.list_scenarios(db_session, run.research_run_id)

    assert run.status == RESEARCH_RUN_PENDING
    assert run.total_scenarios == 8
    assert len(scenarios) == 8
    assert [scenario.sequence for scenario in scenarios] == list(range(8))
    assert all(scenario.status == RESEARCH_SCENARIO_PENDING for scenario in scenarios)
    assert len({scenario.workload_group_id for scenario in scenarios}) == 4


def test_the_plan_is_reproducible_for_a_given_seed(db_session, research_enabled):
    first = service.create_run(db_session, dict(SMOKE_CONFIG))
    service.cancel_run(db_session, first)
    second = service.create_run(db_session, dict(SMOKE_CONFIG))

    def shape(run_id):
        return [
            (s.sequence, s.workload_group_id, s.scenario_type, s.generation_seed)
            for s in service.list_scenarios(db_session, run_id)
        ]

    assert shape(first.research_run_id) == shape(second.research_run_id)


def test_expected_outcomes_come_from_the_scenario_type(db_session, run):
    scenarios = service.list_scenarios(db_session, run.research_run_id)

    by_type = {s.scenario_type: s.expected_outcome for s in scenarios}

    assert by_type["HEALTHY"] == "PASSED"
    assert by_type["MISSING_REFERENCED_OBJECT"] == "FAILED"
    assert by_type["VERIFICATION_INFRASTRUCTURE_ERROR"] == "ERROR"
    # Expected outcomes are assertions, not labels: none is recorded as actual.
    assert all(s.actual_outcome is None for s in scenarios)


def test_two_concurrent_runs_are_refused(db_session, run):
    with pytest.raises(service.ResearchConflictError):
        service.create_run(db_session, dict(SMOKE_CONFIG))


@pytest.mark.parametrize(
    "override",
    [
        {"scenario_count": 0},
        {"workload_group_count": 0},
        {"workload_profiles": ["ENORMOUS"]},
        {"scenario_distribution": {"NOT_A_SCENARIO": 1}},
        {"max_concurrent_scenarios": 2},
        {"cleanup_policy": "NEVER_EVER"},
        {"seed": "not-a-number"},
    ],
)
def test_an_invalid_configuration_is_rejected(db_session, research_enabled, override):
    broken = dict(SMOKE_CONFIG, **override)

    with pytest.raises(service.ResearchRequestError):
        service.create_run(db_session, broken)


def test_a_configuration_above_the_hard_limit_is_rejected(db_session, research_enabled):
    limits = service.hard_limits()
    oversized = dict(SMOKE_CONFIG, scenario_count=limits["max_scenarios"] + 1)

    with pytest.raises(service.ResearchRequestError):
        service.create_run(db_session, oversized)


# ---------------------------------------------------------------------------
# Transitions
# ---------------------------------------------------------------------------


def test_start_then_finish(db_session, run):
    started = service.start_run(db_session, run)
    assert started.status == RESEARCH_RUN_RUNNING
    assert started.started_at is not None

    finished = service.finish_run(db_session, started)
    assert finished.status == RESEARCH_RUN_COMPLETED
    assert finished.duration_seconds is not None


def test_a_completed_run_cannot_be_started_again(db_session, run):
    service.start_run(db_session, run)
    service.finish_run(db_session, run)

    with pytest.raises(service.ResearchRequestError):
        service.start_run(db_session, run)


def test_counters_are_derived_from_the_scenarios(db_session, run):
    scenarios = service.list_scenarios(db_session, run.research_run_id)
    service.update_scenario(db_session, scenarios[0], status=RESEARCH_SCENARIO_COMPLETED)
    service.update_scenario(db_session, scenarios[1], status=RESEARCH_SCENARIO_FAILED)
    # Updating the same scenario twice must not double-count.
    service.update_scenario(db_session, scenarios[0], status=RESEARCH_SCENARIO_COMPLETED)

    refreshed = service.refresh_counters(db_session, run.research_run_id)

    assert refreshed.completed_scenarios == 1
    assert refreshed.error_count == 1


def test_update_scenario_rejects_unknown_fields(db_session, run):
    scenario = service.list_scenarios(db_session, run.research_run_id)[0]

    with pytest.raises(service.ResearchRequestError):
        service.update_scenario(db_session, scenario, scenario_type="HEALTHY")
    with pytest.raises(service.ResearchRequestError):
        service.update_scenario(db_session, scenario, expected_outcome="PASSED")


def test_update_scenario_rejects_an_unknown_status(db_session, run):
    scenario = service.list_scenarios(db_session, run.research_run_id)[0]

    with pytest.raises(service.ResearchRequestError):
        service.update_scenario(db_session, scenario, status="MADE_UP")


def test_recording_an_actual_outcome_sets_the_match_flag(db_session, run):
    scenario = next(
        s
        for s in service.list_scenarios(db_session, run.research_run_id)
        if s.scenario_type == "MISSING_REFERENCED_OBJECT"
    )

    updated = service.update_scenario(
        db_session, scenario, actual_outcome=VERIFICATION_PASSED
    )

    assert updated.expected_outcome == "FAILED"
    assert updated.actual_outcome == VERIFICATION_PASSED
    assert updated.outcome_matched_expectation is False


def test_next_pending_scenario_follows_plan_order(db_session, run):
    first = service.next_pending_scenario(db_session, run.research_run_id)
    service.update_scenario(db_session, first, status=RESEARCH_SCENARIO_COMPLETED)
    second = service.next_pending_scenario(db_session, run.research_run_id)

    assert first.sequence == 0
    assert second.sequence == 1


def test_cancelling_skips_the_remaining_scenarios(db_session, run):
    service.start_run(db_session, run)
    scenarios = service.list_scenarios(db_session, run.research_run_id)
    service.update_scenario(db_session, scenarios[0], status=RESEARCH_SCENARIO_COMPLETED)

    cancelled = service.cancel_run(db_session, run)
    remaining = service.list_scenarios(db_session, run.research_run_id)

    assert cancelled.status == RESEARCH_RUN_CANCELLED
    assert remaining[0].status == RESEARCH_SCENARIO_COMPLETED
    assert all(s.status == RESEARCH_SCENARIO_SKIPPED for s in remaining[1:])


# ---------------------------------------------------------------------------
# Restart recovery
# ---------------------------------------------------------------------------


def test_a_restart_marks_in_flight_work_interrupted_not_failed(db_session, run):
    service.start_run(db_session, run)
    scenario = service.next_pending_scenario(db_session, run.research_run_id)
    service.update_scenario(db_session, scenario, status=RESEARCH_SCENARIO_VERIFYING)

    recovered = service.recover_interrupted_runs(db_session)

    reloaded = service.get_run(db_session, run.research_run_id)
    touched = db_session.get(ResearchScenario, scenario.scenario_id)

    assert recovered == 1
    assert reloaded.status == RESEARCH_RUN_INTERRUPTED
    assert touched.status == RESEARCH_SCENARIO_INTERRUPTED
    assert touched.actual_outcome is None


def test_resuming_reopens_interrupted_scenarios(db_session, run):
    service.start_run(db_session, run)
    scenario = service.next_pending_scenario(db_session, run.research_run_id)
    service.update_scenario(db_session, scenario, status=RESEARCH_SCENARIO_VERIFYING)
    service.recover_interrupted_runs(db_session)

    resumed = service.resume_run(db_session, service.get_run(db_session, run.research_run_id))
    reopened = db_session.get(ResearchScenario, scenario.scenario_id)

    assert resumed.status == RESEARCH_RUN_RUNNING
    assert reopened.status == RESEARCH_SCENARIO_PENDING
    assert reopened.error_message is None


def test_a_completed_run_cannot_be_resumed(db_session, run):
    service.start_run(db_session, run)
    service.finish_run(db_session, run)

    with pytest.raises(service.ResearchRequestError):
        service.resume_run(db_session, run)


def test_recovery_is_a_no_op_when_nothing_was_running(db_session, run):
    assert service.recover_interrupted_runs(db_session) == 0


# ---------------------------------------------------------------------------
# Queries
# ---------------------------------------------------------------------------


def test_run_progress_reports_derived_counts(db_session, run):
    service.start_run(db_session, run)
    scenarios = service.list_scenarios(db_session, run.research_run_id)
    service.update_scenario(db_session, scenarios[0], status=RESEARCH_SCENARIO_COMPLETED)

    progress = service.run_progress(db_session, service.get_run(db_session, run.research_run_id))

    assert progress["scenarios_by_status"]["COMPLETED"] == 1
    assert progress["finished_scenarios"] == 1
    assert progress["progress_ratio"] == 0.125


def test_configuration_round_trips_as_json(db_session, run):
    configuration = service.configuration_of(run)

    assert configuration["seed"] == 42
    assert configuration["scenario_count"] == 8
    assert json.loads(run.configuration) == configuration
