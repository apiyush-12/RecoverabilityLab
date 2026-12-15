"""Plan generation: fallback, prediction integration, persistence, explanations.

No operational model exists in this repository, so the fallback path is
the one that will run first in reality. Model-based tests use registry
rows relabelled RESEARCH and stored predictions written by the test; both
exist only inside the test database.
"""
from __future__ import annotations

import json
from dataclasses import replace
from datetime import timedelta

import pytest

from app.models import Backup, MLPrediction, VerificationPlanItem
from app.models.enums import MODEL_ORIGIN_FIXTURE
from app.scheduling import execution, planning
from app.scheduling.explanations import DEFERRED_DISCLAIMER, SELECTED_DISCLAIMER
from app.scheduling.policy import create_policy, defaults, from_record, update_policy, validate
from tests.scheduling_helpers import (
    NOW,
    make_application,
    make_backup,
    make_prediction,
    make_research_model,
)


@pytest.fixture()
def backups(db_session):
    make_application(db_session)
    for index in range(4):
        make_backup(db_session, f"BK-000{index + 1}",
                    created_at=NOW - timedelta(hours=index + 1))
    return [f"BK-000{i + 1}" for i in range(4)]


def _policy(**overrides):
    values = {"verification_budget_seconds": 1000, "maximum_tests_per_plan": 5}
    values.update(overrides)
    return validate(replace(defaults(), **values))


def _items(db_session, plan_id):
    return {i.backup_id: i for i in execution.plan_items(db_session, plan_id)}


# ---------------------------------------------------------------------------
# Fallback without a model
# ---------------------------------------------------------------------------


def test_ml_strategy_without_a_model_falls_back_explicitly(db_session, backups):
    plan = planning.generate_plan(db_session, _policy(scheduling_strategy="UNCERTAINTY_AWARE"))
    assert plan.requested_strategy == "UNCERTAINTY_AWARE"
    assert plan.actual_strategy == "RULE_BASED"
    assert plan.model_status == "MODEL_UNAVAILABLE"
    assert plan.fallback_reason.startswith("MODEL_UNAVAILABLE")
    assert plan.model_id is None and plan.model_version is None


def test_fallback_plan_carries_no_probabilities(db_session, backups):
    plan = planning.generate_plan(db_session, _policy(scheduling_strategy="RISK_ONLY"))
    for item in _items(db_session, plan.plan_id).values():
        assert item.failure_probability is None
        assert item.uncertainty_score is None
        assert item.utility_score is None


def test_fallback_plan_is_still_budget_constrained(db_session, backups):
    plan = planning.generate_plan(db_session, _policy(verification_budget_seconds=300,
                                                      minimum_estimated_test_cost_seconds=120))
    assert plan.estimated_total_cost_seconds <= plan.budget_seconds
    assert plan.selected_count >= 1
    assert plan.selected_count + plan.deferred_count == plan.eligible_count


def test_configured_fallback_strategy_is_used(db_session, backups):
    plan = planning.generate_plan(
        db_session, _policy(scheduling_strategy="RISK_ONLY", fallback_strategy="PERIODIC")
    )
    assert plan.actual_strategy == "PERIODIC"


def test_fixture_origin_active_model_is_refused(db_session, backups):
    make_research_model(db_session, origin=MODEL_ORIGIN_FIXTURE)
    plan = planning.generate_plan(db_session, _policy())
    assert plan.model_status == "MODEL_UNAVAILABLE"
    assert "not research-trained" in plan.fallback_reason


def test_incompatible_schema_model_is_refused(db_session, backups):
    make_research_model(db_session, schema="0.9")
    plan = planning.generate_plan(db_session, _policy())
    assert plan.model_status == "MODEL_UNAVAILABLE"


def test_non_ml_strategy_does_not_consult_the_model(db_session, backups):
    plan = planning.generate_plan(db_session, _policy(scheduling_strategy="NEWEST_FIRST"))
    assert plan.model_status == "NOT_REQUIRED"
    assert plan.actual_strategy == "NEWEST_FIRST"
    assert plan.fallback_reason is None


# ---------------------------------------------------------------------------
# Prediction integration
# ---------------------------------------------------------------------------


def test_fresh_stored_predictions_from_the_active_model_are_used(db_session, backups):
    model = make_research_model(db_session)
    for index, backup_id in enumerate(backups):
        make_prediction(db_session, f"PR-{index}", backup_id, model,
                        probability=0.1 * (index + 1), uncertainty=0.2)
    plan = planning.generate_plan(db_session, _policy())
    assert plan.actual_strategy == "UNCERTAINTY_AWARE"
    assert plan.model_status == "AVAILABLE"
    assert plan.model_id == model.model_id
    items = _items(db_session, plan.plan_id)
    assert items["BK-0004"].failure_probability == pytest.approx(0.4)
    assert items["BK-0004"].prediction_id == "PR-3"
    assert all(i.utility_score is not None for i in items.values())


def test_stale_predictions_are_not_used(db_session, backups):
    """A stale estimate is ignored; regeneration fails here (no artifact) and says so."""
    model = make_research_model(db_session)
    for index, backup_id in enumerate(backups):
        make_prediction(db_session, f"PR-{index}", backup_id, model,
                        predicted_at=NOW - timedelta(days=5))
    plan = planning.generate_plan(db_session, _policy(prediction_max_age_minutes=60))
    stale_ids = {f"PR-{n}" for n in range(len(backups))}
    items = _items(db_session, plan.plan_id)
    assert not {i.prediction_id for i in items.values()} & stale_ids
    assert plan.model_status == "NO_PREDICTIONS_AVAILABLE"
    assert plan.actual_strategy == "RULE_BASED"


def test_predictions_from_another_model_are_never_mixed_in(db_session, backups):
    old = make_research_model(db_session, "ML-0001", active=False)
    make_research_model(db_session, "ML-0002")
    for index, backup_id in enumerate(backups):
        make_prediction(db_session, f"PR-{index}", backup_id, old, probability=0.9)
    plan = planning.generate_plan(db_session, _policy())
    other_model_ids = {f"PR-{n}" for n in range(len(backups))}
    for item in _items(db_session, plan.plan_id).values():
        assert item.failure_probability is None
        assert item.prediction_id not in other_model_ids


def test_partially_available_predictions_keep_the_ml_strategy(db_session, backups):
    model = make_research_model(db_session)
    make_prediction(db_session, "PR-1", "BK-0001", model, probability=0.2, uncertainty=0.1)
    plan = planning.generate_plan(db_session, _policy())
    assert plan.actual_strategy == "UNCERTAINTY_AWARE"
    items = _items(db_session, plan.plan_id)
    assert items["BK-0001"].failure_probability == pytest.approx(0.2)
    unscored = items["BK-0002"]
    assert unscored.failure_probability is None
    assert unscored.prediction_status == "MODEL_UNAVAILABLE"
    assert unscored.uncertainty_component == 1.0
    assert "no usable prediction" in plan.status_detail


def test_unavailable_prediction_status_is_recorded_not_invented(db_session, backups):
    make_research_model(db_session)
    plan = planning.generate_plan(db_session, _policy())
    items = _items(db_session, plan.plan_id)
    assert {i.prediction_status for i in items.values()} == {"MODEL_UNAVAILABLE"}
    assert all(i.failure_probability is None for i in items.values())


def test_planning_never_changes_verification_status(db_session, backups):
    model = make_research_model(db_session)
    for index, backup_id in enumerate(backups):
        make_prediction(db_session, f"PR-{index}", backup_id, model, probability=0.95)
    planning.generate_plan(db_session, _policy())
    db_session.expire_all()
    assert {b.verification_status for b in db_session.query(Backup).all()} == {"UNTESTED"}


# ---------------------------------------------------------------------------
# Persistence and explanations
# ---------------------------------------------------------------------------


def test_every_candidate_is_persisted_with_a_decision(db_session, backups):
    make_backup(db_session, "BK-0009", manifest=False)
    plan = planning.generate_plan(db_session, _policy(verification_budget_seconds=300,
                                                      minimum_estimated_test_cost_seconds=150))
    items = _items(db_session, plan.plan_id)
    assert set(items) == {*backups, "BK-0009"}
    assert items["BK-0009"].decision == "EXCLUDED"
    assert json.loads(items["BK-0009"].decision_reasons) == ["NO_MANIFEST_REFERENCE"]
    assert plan.selected_count == sum(1 for i in items.values() if i.decision == "SELECTED")
    assert plan.deferred_count == sum(1 for i in items.values() if i.decision == "DEFERRED")


def test_items_record_planning_time_evidence(db_session, backups):
    plan = planning.generate_plan(db_session, _policy())
    item = _items(db_session, plan.plan_id)["BK-0001"]
    assert item.verification_status_at_planning == "UNTESTED"
    assert item.estimated_cost_seconds > 0
    assert item.cost_estimation_method == "SIZE_BASED_DEVELOPMENT_ESTIMATE"
    assert item.application_criticality == 0.75
    assert item.urgency_score is not None
    snapshot = json.loads(plan.configuration_snapshot)
    assert snapshot["actual_strategy"] == plan.actual_strategy
    assert snapshot["verification_budget_seconds"] == 1000


def test_fallback_explanations_never_claim_ai_reasons(db_session, backups):
    plan = planning.generate_plan(db_session, _policy())
    for item in _items(db_session, plan.plan_id).values():
        explanation = json.loads(item.explanation)
        codes = {r["code"] for r in explanation["reasons"]}
        assert explanation["model_used"] is False
        assert not codes & {"HIGH_PREDICTED_RISK", "HIGH_UNCERTAINTY", "UNFAMILIAR_INPUT"}
        if item.decision == "SELECTED":
            assert "FALLBACK_STRATEGY_USED" in codes
            assert explanation["disclaimer"] == SELECTED_DISCLAIMER


def test_explanations_reflect_actual_inputs(db_session, backups):
    model = make_research_model(db_session)
    make_prediction(db_session, "PR-1", "BK-0001", model, probability=0.8, uncertainty=0.9)
    plan = planning.generate_plan(db_session, _policy(maximum_tests_per_plan=1))
    items = _items(db_session, plan.plan_id)
    selected = items["BK-0001"]
    assert selected.decision == "SELECTED"
    explanation = json.loads(selected.explanation)
    codes = {r["code"] for r in explanation["reasons"]}
    assert {"HIGH_PREDICTED_RISK", "HIGH_UNCERTAINTY", "HIGH_APPLICATION_CRITICALITY",
            "FITS_REMAINING_BUDGET"} <= codes
    assert "0.80" in next(r["text"] for r in explanation["reasons"]
                          if r["code"] == "HIGH_PREDICTED_RISK")
    deferred = [i for i in items.values() if i.decision == "DEFERRED"]
    assert deferred
    for item in deferred:
        explanation = json.loads(item.explanation)
        assert explanation["disclaimer"] == DEFERRED_DISCLAIMER
        assert "MAXIMUM_TESTS_REACHED" in {r["code"] for r in explanation["reasons"]}


def test_no_template_asserts_corruption():
    from app.scheduling.explanations import TEMPLATES

    for text in TEMPLATES.values():
        lowered = text.lower()
        assert "is corrupted" not in lowered and "will fail" not in lowered


def test_empty_candidate_pool_gives_a_plan_with_nothing_selected(db_session):
    make_application(db_session)
    plan = planning.generate_plan(db_session, _policy())
    assert plan.selected_count == 0 and plan.eligible_count == 0
    assert plan.estimated_total_cost_seconds == 0


def test_policy_edit_does_not_rewrite_an_existing_plan(db_session, backups):
    record = create_policy(db_session, name="nightly",
                           values={"verification_budget_seconds": 900})
    plan = planning.generate_plan(db_session, from_record(record))
    before = (plan.budget_seconds, plan.configuration_snapshot,
              [(i.backup_id, i.decision) for i in execution.plan_items(db_session, plan.plan_id)])
    update_policy(db_session, record, changes={"verification_budget_seconds": 3000,
                                               "scheduling_strategy": "RANDOM"})
    db_session.expire_all()
    after_plan = execution.get_plan(db_session, plan.plan_id)
    after = (after_plan.budget_seconds, after_plan.configuration_snapshot,
             [(i.backup_id, i.decision) for i in execution.plan_items(db_session, plan.plan_id)])
    assert before == after


def test_generated_predictions_do_not_create_other_rows(db_session, backups):
    make_research_model(db_session)
    planning.generate_plan(db_session, _policy())
    # The inference service records its unavailable answers, and nothing else.
    assert db_session.query(MLPrediction).count() == len(backups)
    assert db_session.query(VerificationPlanItem).count() == len(backups)
