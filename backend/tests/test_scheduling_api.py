"""Verification policy and plan endpoints.

Validation at the edge, status codes, the plan lifecycle over HTTP, and the
guarantee that the existing Phase 1-5 routes are still mounted.
"""
from __future__ import annotations

import json
from datetime import timedelta

import pytest

from app.scheduling import cli
from tests.scheduling_helpers import NOW, make_application, make_backup

BASE = "/api/v1"


@pytest.fixture()
def seeded(client, db_session):
    make_application(db_session)
    for index in range(3):
        make_backup(db_session, f"BK-000{index + 1}", created_at=NOW - timedelta(hours=index + 1))
    return client


def _policy(client, **overrides):
    payload = {"name": "nightly", "scheduling_strategy": "PERIODIC",
               "verification_budget_seconds": 900, "maximum_tests_per_plan": 2}
    payload.update(overrides)
    return client.post(f"{BASE}/verification-policies", json=payload)


# ---------------------------------------------------------------------------
# Policies
# ---------------------------------------------------------------------------


def test_policy_create_list_get_and_patch(seeded):
    created = _policy(seeded)
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["policy_id"] == "VPOL-0001"
    assert body["enabled"] is False
    assert body["execution_mode"] == "MANUAL_APPROVAL"
    assert body["automatic_execution_effective"] is False
    assert seeded.get(f"{BASE}/verification-policies").json()[0]["name"] == "nightly"
    assert seeded.get(f"{BASE}/verification-policies/VPOL-0001").status_code == 200
    patched = seeded.patch(f"{BASE}/verification-policies/VPOL-0001",
                           json={"verification_budget_seconds": 1800, "enabled": True})
    assert patched.status_code == 200
    assert patched.json()["verification_budget_seconds"] == 1800
    assert patched.json()["enabled"] is True


@pytest.mark.parametrize(
    "overrides",
    [
        {"risk_weight": -1},
        {"uncertainty_weight": 11},
        {"verification_budget_seconds": 10},
        {"verification_budget_seconds": 999_999},
        {"maximum_tests_per_plan": 0},
        {"maximum_tests_per_plan": 500},
        {"scheduling_strategy": "MAGIC"},
        {"fallback_strategy": "RISK_ONLY"},
        {"schedule_interval_minutes": 1},
        {"unknown_field": 1},
        {"application_scope": []},
    ],
)
def test_invalid_policies_are_refused(seeded, overrides):
    assert _policy(seeded, **overrides).status_code == 422


def test_all_zero_weights_are_refused_for_the_proposed_strategy(seeded):
    response = _policy(seeded, scheduling_strategy="UNCERTAINTY_AWARE", risk_weight=0,
                       uncertainty_weight=0, dependency_weight=0, urgency_weight=0)
    assert response.status_code == 422


def test_scope_must_name_registered_applications(seeded):
    assert _policy(seeded, application_scope=["ghost"]).status_code == 422


def test_duplicate_policy_names_conflict(seeded):
    _policy(seeded)
    assert _policy(seeded).status_code == 409


def test_patch_accepts_the_full_editable_body_the_console_sends(seeded):
    created = _policy(seeded, application_scope=["invoice-management"]).json()
    readonly = {"policy_id", "weights_normalised", "automatic_execution_effective",
                "last_scheduled_at", "created_at", "updated_at"}
    body = {k: v for k, v in created.items() if k not in readonly}
    body.update({"application_scope": None, "description": None, "urgency_weight": 0.5})
    response = seeded.patch(f"{BASE}/verification-policies/VPOL-0001", json=body)
    assert response.status_code == 200, response.text
    assert response.json()["application_scope"] is None
    assert response.json()["urgency_weight"] == 0.5
    rejected = seeded.patch(f"{BASE}/verification-policies/VPOL-0001",
                            json={"policy_id": "VPOL-0009"})
    assert rejected.status_code == 422


def test_unknown_policy_is_404(seeded):
    assert seeded.get(f"{BASE}/verification-policies/VPOL-9999").status_code == 404
    assert seeded.patch(f"{BASE}/verification-policies/VPOL-9999", json={}).status_code == 404


# ---------------------------------------------------------------------------
# Status and candidates
# ---------------------------------------------------------------------------


def test_status_reports_model_unavailable_honestly(seeded):
    body = seeded.get(f"{BASE}/scheduling/status").json()
    assert body["model_status"] == "MODEL_UNAVAILABLE"
    assert body["automatic_execution_allowed"] is False
    assert body["default_eligible_candidate_count"] == 3
    assert len(body["strategies"]) == 6


def test_candidates_preview_is_read_only(seeded, db_session):
    body = seeded.get(f"{BASE}/scheduling/candidates").json()
    assert body["eligible_count"] == 3
    assert body["model_available"] is False
    assert all(c["failure_probability"] is None for c in body["eligible"])
    assert all(c["estimated_cost_seconds"] > 0 for c in body["eligible"])
    from app.models import MLPrediction, VerificationPlan

    assert db_session.query(MLPrediction).count() == 0
    assert db_session.query(VerificationPlan).count() == 0


def test_evaluations_show_an_honest_empty_state(seeded, tmp_path, monkeypatch):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "research_data_dir", str(tmp_path))
    body = seeded.get(f"{BASE}/scheduling/evaluations").json()
    assert body["count"] == 0
    assert "No scheduling evaluation has been run" in body["empty_state_message"]


# ---------------------------------------------------------------------------
# Plans
# ---------------------------------------------------------------------------


def test_plan_lifecycle_over_http(seeded):
    _policy(seeded)
    created = seeded.post(f"{BASE}/scheduling/plans", json={"policy_id": "VPOL-0001"})
    assert created.status_code == 201, created.text
    plan = created.json()
    assert plan["status"] == "DRAFT"
    assert plan["estimated_used_seconds"] <= plan["budget_seconds"]
    plan_id = plan["plan_id"]

    items = seeded.get(f"{BASE}/scheduling/plans/{plan_id}/items").json()
    assert items["count"] == 3
    selected = seeded.get(f"{BASE}/scheduling/plans/{plan_id}/items",
                          params={"decision": "SELECTED"}).json()
    assert selected["count"] == plan["selected_count"]

    assert seeded.post(f"{BASE}/scheduling/plans/{plan_id}/execute").status_code == 409
    assert seeded.post(f"{BASE}/scheduling/plans/{plan_id}/approve").status_code == 200
    assert seeded.post(f"{BASE}/scheduling/plans/{plan_id}/approve").status_code == 409
    executed = seeded.post(f"{BASE}/scheduling/plans/{plan_id}/execute")
    assert executed.status_code == 202
    assert executed.json()["status"] == "RUNNING"

    report = seeded.get(f"{BASE}/scheduling/plans/{plan_id}/report").json()
    assert report["budget"]["overrun_occurred"] is False
    assert any("not AI-generated" in note for note in report["notes"])

    cancelled = seeded.post(f"{BASE}/scheduling/plans/{plan_id}/cancel",
                            json={"reason": "test"})
    assert cancelled.status_code == 200 and cancelled.json()["status"] == "CANCELLED"
    assert seeded.post(f"{BASE}/scheduling/plans/{plan_id}/cancel").status_code == 409


def test_plan_without_policy_uses_development_defaults_and_falls_back(seeded):
    created = seeded.post(f"{BASE}/scheduling/plans", json={})
    assert created.status_code == 201
    body = created.json()
    assert body["requested_strategy"] == "UNCERTAINTY_AWARE"
    assert body["actual_strategy"] == "RULE_BASED"
    assert body["model_status"] == "MODEL_UNAVAILABLE"
    assert body["ai_assisted"] is False and body["fallback_used"] is True
    snapshot = body["configuration_snapshot"]
    assert snapshot["weights"]["risk"] == 1.0


@pytest.mark.parametrize(
    "payload",
    [
        {"verification_budget_seconds": 0},
        {"maximum_tests_per_plan": 51},
        {"scheduling_strategy": "BEST"},
        {"risk_weight": -0.5},
        {"execution_mode": "AUTOMATIC"},
        {"application_scope": ["ghost"]},
    ],
)
def test_invalid_plan_requests_are_refused(seeded, payload):
    assert seeded.post(f"{BASE}/scheduling/plans", json=payload).status_code == 422


def test_plan_for_unknown_policy_is_404(seeded):
    assert seeded.post(f"{BASE}/scheduling/plans",
                       json={"policy_id": "VPOL-0404"}).status_code == 404


def test_unknown_plan_is_404(seeded):
    for path in ("", "/items", "/report"):
        assert seeded.get(f"{BASE}/scheduling/plans/VP-9999{path}").status_code == 404
    for action in ("approve", "execute", "cancel"):
        assert seeded.post(f"{BASE}/scheduling/plans/VP-9999/{action}").status_code == 404


def test_plan_list_filters_by_status(seeded):
    seeded.post(f"{BASE}/scheduling/plans", json={})
    assert len(seeded.get(f"{BASE}/scheduling/plans", params={"status": "DRAFT"}).json()) == 1
    assert seeded.get(f"{BASE}/scheduling/plans", params={"status": "BOGUS"}).status_code == 400


def test_no_response_exposes_a_credential(seeded):
    from app.config import get_settings

    settings = get_settings()
    seeded.post(f"{BASE}/scheduling/plans", json={})
    for path in ("/scheduling/status", "/scheduling/candidates", "/scheduling/plans"):
        text = seeded.get(f"{BASE}{path}").text
        for secret in (settings.demo_postgres_password, settings.backup_s3_secret_key):
            assert secret not in text


def test_existing_routes_are_still_mounted(seeded):
    for path in ("/health", "/applications", "/backups", "/verifications", "/ml/status",
                 "/research/status"):
        assert seeded.get(f"{BASE}{path}").status_code != 404, path


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def test_cli_plan_and_explain(seeded, capsys):
    assert cli.main(["plan", "--strategy", "NEWEST_FIRST", "--budget", "900"]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["actual_strategy"] == "NEWEST_FIRST"
    assert cli.main(["explain", "--plan-id", plan["plan_id"]]) == 0
    explained = json.loads(capsys.readouterr().out)
    assert len(explained["decisions"]) == 3


def test_cli_reports_errors_without_a_traceback(seeded, capsys):
    assert cli.main(["approve", "--plan-id", "VP-0404"]) == 2
    assert "not found" in json.loads(capsys.readouterr().out)["error"]
