"""Plan lifecycle, dispatch and runtime budget accounting.

Verifications are dispatched through the real Phase 3 request path. Their
completion is simulated with the real Phase 3 finaliser, and one test
drives the full worker job against a test-double verifier client, so the
scheduler is exercised against the same code a live run would use.
"""
from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from app.config import get_settings
from app.models import Backup, Job, VerificationPlanItem, VerificationRun
from app.scheduling import execution, planning
from app.scheduling.execution import PlanStateError
from app.scheduling.policy import create_policy, defaults, validate
from app.services import jobs as job_service
from app.services import verification as verification_service
from tests.scheduling_helpers import NOW, make_application, make_backup


@pytest.fixture()
def backups(db_session):
    make_application(db_session)
    for index in range(3):
        make_backup(db_session, f"BK-000{index + 1}",
                    created_at=NOW - timedelta(hours=10 - index))
    return ["BK-0001", "BK-0002", "BK-0003"]


def _policy(**overrides):
    values = {"scheduling_strategy": "PERIODIC", "verification_budget_seconds": 900,
              "maximum_tests_per_plan": 3, "minimum_estimated_test_cost_seconds": 200}
    values.update(overrides)
    return validate(replace(defaults(), **values))


def _running_plan(db_session, **overrides):
    plan = planning.generate_plan(db_session, _policy(**overrides))
    execution.approve_plan(db_session, plan.plan_id)
    return execution.start_execution(db_session, plan.plan_id)


def _selected(db_session, plan_id):
    return execution.plan_items(db_session, plan_id, decision="SELECTED")


def _finish(db_session, verification_id, *, status="PASSED", duration=200.0):
    """Close a run with the real Phase 3 finaliser, with a controlled duration."""
    run = db_session.get(VerificationRun, verification_id)
    job = db_session.query(Job).filter(Job.verification_id == verification_id).one()
    run.started_at = datetime.now(timezone.utc) - timedelta(seconds=duration)
    run.status = "RUNNING"
    db_session.commit()
    verification_service._finalise(
        db_session, run, job, status=status,
        failure_category=None if status in ("PASSED", "FAILED") else "INFRA_TIMEOUT",
        failure_summary=None,
    )


def _dispatched(db_session, plan_id):
    return [i for i in _selected(db_session, plan_id) if i.execution_status == "DISPATCHED"]


# ---------------------------------------------------------------------------
# Approval and reservations
# ---------------------------------------------------------------------------


def test_approval_reserves_the_selected_backups(db_session, backups):
    plan = planning.generate_plan(db_session, _policy())
    execution.approve_plan(db_session, plan.plan_id)
    selected = _selected(db_session, plan.plan_id)
    assert selected and all(i.reservation_active for i in selected)
    assert all(i.execution_status == "PENDING" for i in selected)


def test_an_empty_plan_cannot_be_approved(db_session):
    make_application(db_session)
    plan = planning.generate_plan(db_session, _policy())
    with pytest.raises(PlanStateError, match="nothing to approve"):
        execution.approve_plan(db_session, plan.plan_id)


def test_only_a_draft_can_be_approved(db_session, backups):
    plan = planning.generate_plan(db_session, _policy())
    execution.approve_plan(db_session, plan.plan_id)
    with pytest.raises(PlanStateError):
        execution.approve_plan(db_session, plan.plan_id)


def test_two_plans_cannot_reserve_the_same_backup(db_session, backups):
    first = planning.generate_plan(db_session, _policy())
    second = planning.generate_plan(db_session, _policy())
    execution.approve_plan(db_session, first.plan_id)
    with pytest.raises(PlanStateError, match="reserved"):
        execution.approve_plan(db_session, second.plan_id)


def test_reservation_uniqueness_is_enforced_by_the_database(db_session, backups):
    first = planning.generate_plan(db_session, _policy())
    second = planning.generate_plan(db_session, _policy())
    execution.approve_plan(db_session, first.plan_id)
    item = _selected(db_session, second.plan_id)[0]
    item.reservation_active = True
    with pytest.raises(Exception):
        db_session.commit()
    db_session.rollback()


def test_a_reserved_backup_is_excluded_from_the_next_plan(db_session, backups):
    first = planning.generate_plan(db_session, _policy())
    execution.approve_plan(db_session, first.plan_id)
    second = planning.generate_plan(db_session, _policy())
    reasons = {i.backup_id: json.loads(i.decision_reasons)
               for i in execution.plan_items(db_session, second.plan_id)}
    for item in _selected(db_session, first.plan_id):
        assert reasons[item.backup_id] == ["RESERVED_BY_ACTIVE_PLAN"]


def test_overlapping_active_plans_for_one_policy_are_refused(db_session, backups):
    make_backup(db_session, "BK-0004")
    record = create_policy(db_session, name="p", values={
        "scheduling_strategy": "PERIODIC", "maximum_tests_per_plan": 1,
        "verification_budget_seconds": 900})
    from app.scheduling.policy import from_record

    first = planning.generate_plan(db_session, from_record(record))
    second = planning.generate_plan(db_session, from_record(record))
    execution.approve_plan(db_session, first.plan_id)
    with pytest.raises(PlanStateError, match="still active"):
        execution.approve_plan(db_session, second.plan_id)


def test_execute_requires_approval(db_session, backups):
    plan = planning.generate_plan(db_session, _policy())
    with pytest.raises(PlanStateError):
        execution.start_execution(db_session, plan.plan_id)


# ---------------------------------------------------------------------------
# Dispatch
# ---------------------------------------------------------------------------


def test_tick_dispatches_the_first_item_through_the_phase3_path(db_session, backups):
    plan = _running_plan(db_session)
    result = execution.tick(db_session)
    assert result["plans"][plan.plan_id] == "DISPATCHED"
    first = _selected(db_session, plan.plan_id)[0]
    assert first.execution_status == "DISPATCHED"
    run = db_session.get(VerificationRun, first.verification_id)
    assert run.trigger_type == "SCHEDULED"
    assert run.status == "QUEUED"
    assert db_session.get(Backup, first.backup_id).verification_status == "VERIFYING"


def test_dispatch_is_sequential_and_never_duplicated(db_session, backups):
    plan = _running_plan(db_session)
    execution.tick(db_session)
    for _ in range(3):
        assert execution.tick(db_session)["plans"][plan.plan_id] == "WAITING_FOR_VERIFICATION"
    assert len(_dispatched(db_session, plan.plan_id)) == 1
    assert db_session.query(VerificationRun).count() == 1


def test_outcomes_and_actual_costs_are_recorded_then_the_next_item_dispatches(db_session, backups):
    plan = _running_plan(db_session)
    execution.tick(db_session)
    first = _dispatched(db_session, plan.plan_id)[0]
    _finish(db_session, first.verification_id, status="FAILED", duration=250.0)
    assert execution.tick(db_session)["plans"][plan.plan_id] == "DISPATCHED"
    db_session.expire_all()
    first = db_session.get(VerificationPlanItem, first.id)
    assert first.execution_status == "COMPLETED"
    assert first.verification_outcome == "FAILED"
    assert first.actual_cost_seconds == pytest.approx(250.0, abs=2)
    assert first.reservation_active is False
    refreshed = execution.get_plan(db_session, plan.plan_id)
    assert refreshed.actual_consumed_seconds == pytest.approx(250.0, abs=2)
    assert refreshed.failed_count == 1


def test_a_full_plan_completes_and_reports_outcomes(db_session, backups):
    plan = _running_plan(db_session)
    outcomes = iter(["PASSED", "FAILED", "PASSED"])
    for _ in range(10):
        execution.tick(db_session)
        dispatched = _dispatched(db_session, plan.plan_id)
        if not dispatched:
            break
        _finish(db_session, dispatched[0].verification_id, status=next(outcomes), duration=150)
    db_session.expire_all()
    plan = execution.get_plan(db_session, plan.plan_id)
    assert plan.status == "COMPLETED"
    assert (plan.passed_count, plan.failed_count, plan.inconclusive_count) == (2, 1, 0)
    assert plan.budget_overrun_seconds == 0
    assert plan.completed_at is not None


def test_inconclusive_outcome_makes_the_plan_partially_completed(db_session, backups):
    plan = _running_plan(db_session, maximum_tests_per_plan=1)
    execution.tick(db_session)
    _finish(db_session, _dispatched(db_session, plan.plan_id)[0].verification_id,
            status="ERROR", duration=60)
    execution.tick(db_session)
    plan = execution.get_plan(db_session, plan.plan_id)
    assert plan.status == "PARTIALLY_COMPLETED"
    assert plan.inconclusive_count == 1


def test_an_overrun_stops_further_dispatch_and_is_reported(db_session, backups):
    plan = _running_plan(db_session)
    execution.tick(db_session)
    first = _dispatched(db_session, plan.plan_id)[0]
    _finish(db_session, first.verification_id, duration=1000.0)
    for _ in range(3):
        execution.tick(db_session)
    db_session.expire_all()
    plan = execution.get_plan(db_session, plan.plan_id)
    assert plan.budget_overrun_seconds == pytest.approx(100.0, abs=2)
    skipped = [i for i in _selected(db_session, plan.plan_id) if i.execution_status == "SKIPPED"]
    assert skipped
    assert all("INSUFFICIENT_EXECUTION_BUDGET" in i.execution_detail for i in skipped)
    assert plan.status == "PARTIALLY_COMPLETED"
    assert db_session.query(VerificationRun).count() == 1


def test_a_candidate_that_became_ineligible_is_skipped_with_its_reason(db_session, backups):
    plan = _running_plan(db_session, maximum_tests_per_plan=1)
    item = _selected(db_session, plan.plan_id)[0]
    backup = db_session.get(Backup, item.backup_id)
    backup.verification_status = "VERIFIED"
    backup.last_verification_at = backup.last_verified_at = datetime.now(timezone.utc)
    db_session.commit()
    execution.tick(db_session)
    db_session.expire_all()
    item = db_session.get(VerificationPlanItem, item.id)
    assert item.execution_status == "SKIPPED"
    assert "RECENTLY_VERIFIED" in item.execution_detail
    assert execution.get_plan(db_session, plan.plan_id).status == "FAILED"


def test_a_busy_recovery_environment_makes_the_plan_wait(db_session, backups):
    make_backup(db_session, "BK-0099", created_at=NOW - timedelta(hours=1))
    plan = _running_plan(db_session, maximum_tests_per_plan=1)
    manual, _job = verification_service.request_verification(
        db_session, db_session.get(Backup, "BK-0099"))
    assert execution.tick(db_session)["plans"][plan.plan_id] == "WAITING_FOR_ENVIRONMENT"
    assert not _dispatched(db_session, plan.plan_id)
    assert manual.verification_id not in {i.verification_id
                                          for i in _selected(db_session, plan.plan_id)}


# ---------------------------------------------------------------------------
# Cancellation and interruption
# ---------------------------------------------------------------------------


def test_cancel_releases_pending_reservations(db_session, backups):
    plan = planning.generate_plan(db_session, _policy())
    execution.approve_plan(db_session, plan.plan_id)
    execution.cancel_plan(db_session, plan.plan_id, reason="test")
    items = _selected(db_session, plan.plan_id)
    assert all(not i.reservation_active and i.execution_status == "CANCELLED" for i in items)
    assert execution.get_plan(db_session, plan.plan_id).status == "CANCELLED"


def test_cancelling_a_running_plan_still_records_the_running_verification(db_session, backups):
    plan = _running_plan(db_session)
    execution.tick(db_session)
    running = _dispatched(db_session, plan.plan_id)[0]
    execution.cancel_plan(db_session, plan.plan_id)
    _finish(db_session, running.verification_id, duration=100)
    execution.tick(db_session)
    db_session.expire_all()
    item = db_session.get(VerificationPlanItem, running.id)
    assert item.execution_status == "COMPLETED" and not item.reservation_active
    assert db_session.query(VerificationRun).count() == 1
    assert execution.get_plan(db_session, plan.plan_id).status == "CANCELLED"


def test_restart_interrupts_running_plans_and_resume_continues(db_session, backups):
    plan = _running_plan(db_session)
    execution.tick(db_session)
    in_flight = _dispatched(db_session, plan.plan_id)[0]
    job_service.recover_interrupted_jobs(db_session, "new-worker")
    verification_service.recover_interrupted_runs(db_session)
    assert execution.recover_interrupted_plans(db_session) == 1
    assert execution.get_plan(db_session, plan.plan_id).status == "INTERRUPTED"
    execution.tick(db_session)
    db_session.expire_all()
    item = db_session.get(VerificationPlanItem, in_flight.id)
    assert item.verification_outcome == "INTERRUPTED"
    pending = [i for i in _selected(db_session, plan.plan_id) if i.execution_status == "PENDING"]
    assert pending and all(i.reservation_active for i in pending)
    execution.start_execution(db_session, plan.plan_id)
    assert execution.tick(db_session)["plans"][plan.plan_id] == "DISPATCHED"


# ---------------------------------------------------------------------------
# Worker integration with a test-double verifier client
# ---------------------------------------------------------------------------


def test_dispatched_item_runs_through_the_real_verification_job(db_session, backups, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "verifier_poll_seconds", 0)
    calls = {}

    def fake_start(**payload):
        calls["start"] = payload
        return {"status": "QUEUED"}

    def fake_poll(verification_id):
        return {"status": "PASSED", "stage": "VERIFICATION_FINISHED", "checks": [],
                "checks_total": 5, "checks_passed": 5, "cleanup_status": "COMPLETED"}

    from app.services import verifier_client

    monkeypatch.setattr(verifier_client, "start", fake_start)
    monkeypatch.setattr(verifier_client, "poll", fake_poll)

    plan = _running_plan(db_session, maximum_tests_per_plan=1)
    execution.tick(db_session)
    job = job_service.claim_next_queued_job(db_session, "test-worker")
    assert job is not None and job.job_type == "VERIFICATION"
    verification_service.execute_verification_job(db_session, job)
    execution.tick(db_session)
    db_session.expire_all()
    plan = execution.get_plan(db_session, plan.plan_id)
    item = _selected(db_session, plan.plan_id)[0]
    assert calls["start"]["backup_id"] == item.backup_id
    assert item.verification_outcome == "PASSED"
    assert plan.status == "COMPLETED"
    assert db_session.get(Backup, item.backup_id).verification_status == "VERIFIED"


# ---------------------------------------------------------------------------
# Periodic generation
# ---------------------------------------------------------------------------


def _scheduled_policy(db_session, **values):
    base = {"scheduling_strategy": "PERIODIC", "verification_budget_seconds": 900,
            "maximum_tests_per_plan": 1}
    base.update(values)
    enabled = base.pop("enabled", True)
    return create_policy(db_session, name="scheduled", enabled=enabled, values=base)


def test_disabled_policies_generate_nothing(db_session, backups):
    _scheduled_policy(db_session, enabled=False)
    assert execution.generate_scheduled_plans(db_session) == []


def test_enabled_policy_generates_a_draft_by_default(db_session, backups):
    _scheduled_policy(db_session)
    created = execution.generate_scheduled_plans(db_session)
    assert len(created) == 1
    plan = execution.get_plan(db_session, created[0])
    assert plan.status == "DRAFT" and plan.trigger_type == "SCHEDULED"


def test_automatic_mode_needs_the_deployment_switch(db_session, backups, monkeypatch):
    _scheduled_policy(db_session, execution_mode="AUTOMATIC")
    created = execution.generate_scheduled_plans(db_session)
    assert execution.get_plan(db_session, created[0]).status == "DRAFT"


def test_automatic_mode_with_the_switch_starts_execution(db_session, backups, monkeypatch):
    monkeypatch.setattr(get_settings(), "scheduling_automatic_execution_allowed", True)
    _scheduled_policy(db_session, execution_mode="AUTOMATIC")
    created = execution.generate_scheduled_plans(db_session)
    assert execution.get_plan(db_session, created[0]).status == "RUNNING"


def test_an_open_plan_suppresses_the_next_cycle(db_session, backups):
    record = _scheduled_policy(db_session, schedule_interval_minutes=15)
    assert len(execution.generate_scheduled_plans(db_session)) == 1
    record.last_scheduled_at = datetime.now(timezone.utc) - timedelta(hours=1)
    db_session.commit()
    assert execution.generate_scheduled_plans(db_session) == []


def test_interval_has_to_elapse(db_session, backups):
    record = _scheduled_policy(db_session)
    created = execution.generate_scheduled_plans(db_session)
    execution.cancel_plan(db_session, created[0])
    assert execution.generate_scheduled_plans(db_session) == []
    record.last_scheduled_at = datetime.now(timezone.utc) - timedelta(days=2)
    db_session.commit()
    assert len(execution.generate_scheduled_plans(db_session)) == 1


def test_no_plan_is_created_when_nothing_is_eligible(db_session):
    make_application(db_session)
    _scheduled_policy(db_session)
    assert execution.generate_scheduled_plans(db_session) == []
