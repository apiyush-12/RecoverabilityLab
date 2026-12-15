"""Candidate discovery and eligibility.

Every excluded backup must carry a reason, research material must never
reach a normal plan, and a recently verified backup must not be retested
on every cycle.
"""
from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

import pytest

from app.config import get_settings
from app.models import VerificationPlan, VerificationPlanItem
from app.scheduling import candidates as discovery
from app.scheduling.policy import PolicyError, defaults, validate
from tests.scheduling_helpers import NOW, make_application, make_backup, make_run


@pytest.fixture()
def app_id(db_session):
    make_application(db_session)
    return "invoice-management"


def _pool(db_session, **policy_overrides):
    policy = validate(replace(defaults(), **policy_overrides))
    return discovery.discover(db_session, policy, now=NOW)


def _reasons(pool, backup_id):
    for record in pool.excluded:
        if record.backup_id == backup_id:
            return record.exclusion_reasons
    return None


def test_untested_completed_backup_is_eligible(db_session, app_id):
    make_backup(db_session, "BK-0001")
    pool = _pool(db_session)
    assert [r.backup_id for r in pool.eligible] == ["BK-0001"]
    assert pool.eligible[0].eligibility_reasons == ["NEVER_VERIFIED"]


def test_incomplete_backups_are_counted_not_listed(db_session, app_id):
    make_backup(db_session, "BK-0001", status="FAILED")
    make_backup(db_session, "BK-0002", status="RUNNING")
    pool = _pool(db_session)
    assert pool.eligible == [] and pool.excluded == []
    assert pool.incomplete_backup_count == 2


def test_backup_without_manifest_is_excluded_with_reason(db_session, app_id):
    make_backup(db_session, "BK-0001", manifest=False)
    assert _reasons(_pool(db_session), "BK-0001") == ["NO_MANIFEST_REFERENCE"]


def test_currently_verifying_backup_is_excluded(db_session, app_id):
    make_backup(db_session, "BK-0001", verification_status="VERIFYING")
    assert "CURRENTLY_VERIFYING" in _reasons(_pool(db_session), "BK-0001")


def test_recently_verified_backup_is_not_retested(db_session, app_id):
    make_backup(db_session, "BK-0001", verification_status="VERIFIED",
                last_verification_at=NOW - timedelta(hours=5),
                last_verified_at=NOW - timedelta(hours=5))
    assert _reasons(_pool(db_session), "BK-0001") == ["RECENTLY_VERIFIED"]


def test_stale_verified_evidence_becomes_eligible(db_session, app_id):
    make_backup(db_session, "BK-0001", verification_status="VERIFIED",
                last_verification_at=NOW - timedelta(hours=800),
                last_verified_at=NOW - timedelta(hours=800))
    pool = _pool(db_session, verified_backup_retest_interval_hours=720)
    assert pool.eligible[0].eligibility_reasons == ["STALE_VERIFICATION_EVIDENCE"]


def test_failed_backup_waits_for_its_retest_interval(db_session, app_id):
    make_backup(db_session, "BK-0001", verification_status="VERIFICATION_FAILED",
                last_verification_at=NOW - timedelta(hours=2))
    make_backup(db_session, "BK-0002", verification_status="VERIFICATION_FAILED",
                last_verification_at=NOW - timedelta(hours=30))
    pool = _pool(db_session, failed_backup_retest_interval_hours=24)
    assert _reasons(pool, "BK-0001") == ["FAILED_RETEST_NOT_DUE"]
    assert [r.backup_id for r in pool.eligible] == ["BK-0002"]
    assert pool.eligible[0].eligibility_reasons == ["RETEST_AFTER_FAILURE"]


def test_inconclusive_backup_is_retested_after_its_interval(db_session, app_id):
    make_backup(db_session, "BK-0001", verification_status="INCONCLUSIVE",
                last_verification_at=NOW - timedelta(hours=1))
    make_backup(db_session, "BK-0002", verification_status="INCONCLUSIVE",
                last_verification_at=NOW - timedelta(hours=10))
    pool = _pool(db_session, inconclusive_retest_interval_hours=6)
    assert _reasons(pool, "BK-0001") == ["INCONCLUSIVE_RETEST_NOT_DUE"]
    assert pool.eligible[0].eligibility_reasons == ["RETEST_AFTER_INCONCLUSIVE"]


def test_research_fixture_is_always_excluded(db_session, app_id):
    make_backup(db_session, "BK-RSC-CORRUPT-RS-0001",
                repository_prefix="research/fixtures/BK-RSC-CORRUPT-RS-0001")
    assert "RESEARCH_FIXTURE" in _reasons(_pool(db_session), "BK-RSC-CORRUPT-RS-0001")


def test_research_workload_backup_is_excluded_from_normal_plans(db_session, app_id):
    make_application(db_session, "research-workload", research=True)
    make_backup(db_session, "BK-0009", "research-workload")
    make_backup(db_session, "BK-0001")
    pool = _pool(db_session)
    assert [r.backup_id for r in pool.eligible] == ["BK-0001"]
    assert _reasons(pool, "BK-0009") == ["RESEARCH_WORKLOAD_BACKUP"]


def test_research_backups_need_research_mode_to_be_included(db_session, app_id, monkeypatch):
    with pytest.raises(PolicyError):
        validate(replace(defaults(), include_research_backups=True))
    monkeypatch.setattr(get_settings(), "research_mode_enabled", True)
    make_application(db_session, "research-workload", research=True)
    make_backup(db_session, "BK-0009", "research-workload")
    pool = _pool(db_session, include_research_backups=True)
    assert [r.backup_id for r in pool.eligible] == ["BK-0009"]


def test_backup_reserved_by_an_active_plan_is_excluded(db_session, app_id):
    make_backup(db_session, "BK-0001")
    db_session.add(VerificationPlan(
        plan_id="VP-0001", requested_strategy="PERIODIC", actual_strategy="PERIODIC",
        configuration_version="x", scheduler_version="6.0", budget_seconds=600,
        maximum_tests=1, status="APPROVED",
    ))
    db_session.add(VerificationPlanItem(plan_id="VP-0001", backup_id="BK-0001",
                                        application_id=app_id, decision="SELECTED",
                                        execution_status="PENDING", reservation_active=True))
    db_session.commit()
    assert _reasons(_pool(db_session), "BK-0001") == ["RESERVED_BY_ACTIVE_PLAN"]


def test_application_scope_limits_the_pool(db_session, app_id):
    make_application(db_session, "other-app")
    make_backup(db_session, "BK-0001")
    make_backup(db_session, "BK-0002", "other-app")
    pool = _pool(db_session, application_scope=["other-app"])
    assert [r.backup_id for r in pool.eligible] == ["BK-0002"]
    assert pool.out_of_scope_count == 1


def test_candidate_limit_keeps_the_most_stale(db_session, app_id):
    for index in range(4):
        make_backup(db_session, f"BK-000{index}", created_at=NOW - timedelta(hours=10 * index + 1))
    pool = _pool(db_session, maximum_candidate_count=2)
    assert sorted(r.backup_id for r in pool.eligible) == ["BK-0002", "BK-0003"]
    assert {tuple(r.exclusion_reasons) for r in pool.excluded} == {("CANDIDATE_LIMIT_REACHED",)}


def test_eligible_records_carry_planning_inputs(db_session, app_id):
    make_backup(db_session, "BK-0001", warning_count=2, file_count_change=-3)
    record = _pool(db_session).eligible[0]
    assert record.criticality == 0.75
    assert record.cost is None  # no history passed to discover() here
    assert record.urgency is not None and 0 <= record.urgency.urgency <= 1
    assert "WARNINGS_RECORDED" in record.rule_findings
    assert "OBJECT_COUNT_DECREASED" in record.rule_findings
    # Two protected services known; schema change and manifest counts unknown.
    assert record.dependency_indicator == 0.5


def test_application_recent_failure_is_a_rule_finding(db_session, app_id):
    make_backup(db_session, "BK-0001", verification_status="VERIFICATION_FAILED",
                last_verification_at=NOW - timedelta(hours=50))
    make_run(db_session, "VR-0001", "BK-0001", status="FAILED",
             completed_at=NOW - timedelta(hours=50))
    make_backup(db_session, "BK-0002")
    pool = _pool(db_session)
    record = next(r for r in pool.eligible if r.backup_id == "BK-0002")
    assert "APPLICATION_RECENT_FAILURE" in record.rule_findings


def test_recheck_ignores_the_plans_own_reservation(db_session, app_id):
    backup = make_backup(db_session, "BK-0001")
    db_session.add(VerificationPlan(
        plan_id="VP-0001", requested_strategy="PERIODIC", actual_strategy="PERIODIC",
        configuration_version="x", scheduler_version="6.0", budget_seconds=600,
        maximum_tests=1, status="RUNNING",
    ))
    db_session.add(VerificationPlanItem(plan_id="VP-0001", backup_id="BK-0001",
                                        application_id=app_id, decision="SELECTED",
                                        execution_status="PENDING", reservation_active=True))
    db_session.commit()
    ok, reasons = discovery.recheck_before_dispatch(db_session, backup, defaults(), "VP-0001")
    assert ok, reasons
    ok, reasons = discovery.recheck_before_dispatch(db_session, backup, defaults(), "VP-0099")
    assert not ok and reasons == ["RESERVED_BY_ACTIVE_PLAN"]
