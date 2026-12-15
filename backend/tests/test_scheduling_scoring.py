"""Scheduling inputs and the utility formula.

The formula is a research hypothesis, so what these tests protect is that
it is computed exactly as documented, stays finite and bounded, and never
turns a missing value into a confident one.
"""
from __future__ import annotations

import math

import pytest

from app.scheduling.scoring import (
    RULE_DETERMINISTIC_FINDING,
    RULE_WARNINGS,
    RULES,
    ScoringError,
    Weights,
    compute_utility,
    dependency_indicator,
    effective_uncertainty,
    normalise_criticality,
    rule_findings,
    rule_score,
    verification_urgency,
)

WEIGHTS = Weights(risk=1.0, uncertainty=0.5, dependency=0.25, urgency=0.25)


def _utility(**overrides):
    values = dict(
        weights=WEIGHTS,
        failure_probability=0.4,
        prediction_available=True,
        uncertainty_score=0.6,
        unfamiliar_input=False,
        criticality=0.75,
        dependency=0.5,
        urgency=0.2,
        estimated_cost_seconds=200.0,
    )
    values.update(overrides)
    return compute_utility(**values)


@pytest.mark.parametrize(
    "label, expected",
    [("low", 0.25), ("medium", 0.5), ("HIGH", 0.75), ("critical", 1.0)],
)
def test_criticality_scale_matches_the_application_schema(label, expected):
    assert normalise_criticality(label) == (expected, True)


def test_unknown_criticality_is_medium_and_flagged_unknown():
    assert normalise_criticality(None) == (0.5, False)
    assert normalise_criticality("galactic") == (0.5, False)


def test_utility_matches_the_documented_formula():
    result = _utility()
    risk = 0.4 * 0.75
    expected = 1.0 * risk + 0.5 * 0.6 + 0.25 * 0.5 + 0.25 * 0.2
    assert result.risk_component == pytest.approx(risk)
    assert result.utility == pytest.approx(expected)
    assert result.priority == pytest.approx(expected / 200.0)


def test_missing_prediction_is_not_silently_zero_risk():
    """No probability: no risk term, flagged, and maximal uncertainty instead."""
    result = _utility(failure_probability=None, prediction_available=False,
                      uncertainty_score=None)
    assert result.risk_component == 0.0
    assert "PREDICTION_UNAVAILABLE" in result.flags
    assert result.uncertainty_component == 1.0


def test_missing_uncertainty_estimate_is_treated_as_maximal():
    value, flags = effective_uncertainty(
        prediction_available=True, uncertainty_score=None, unfamiliar_input=False
    )
    assert value == 1.0
    assert "UNCERTAINTY_UNAVAILABLE_TREATED_AS_MAX" in flags


def test_unfamiliar_input_raises_uncertainty_to_the_floor():
    value, flags = effective_uncertainty(
        prediction_available=True, uncertainty_score=0.05, unfamiliar_input=True
    )
    assert value == 0.5
    assert "UNFAMILIAR_INPUT_UNCERTAINTY_FLOOR" in flags


def test_unknown_dependency_contributes_nothing_and_is_flagged():
    result = _utility(dependency=None)
    assert result.dependency_component == 0.0
    assert "DEPENDENCY_UNKNOWN" in result.flags


def test_risk_only_weights_ignore_criticality():
    weights = Weights(1.0, 0.0, 0.0, 0.0, use_criticality=False)
    low = _utility(weights=weights, criticality=0.25)
    high = _utility(weights=weights, criticality=1.0)
    assert low.utility == high.utility == pytest.approx(0.4)


def test_zero_cost_cannot_divide_by_zero():
    result = _utility(estimated_cost_seconds=0.0)
    assert math.isfinite(result.priority)


@pytest.mark.parametrize("bad", [float("nan"), float("inf")])
def test_non_finite_inputs_are_refused(bad):
    with pytest.raises(ScoringError):
        _utility(failure_probability=bad)
    with pytest.raises(ScoringError):
        _utility(estimated_cost_seconds=bad)


def test_negative_or_non_finite_weights_are_refused():
    with pytest.raises(ScoringError):
        Weights(-1.0, 0.0, 0.0, 0.0).validate()
    with pytest.raises(ScoringError):
        Weights(float("inf"), 0.0, 0.0, 0.0).validate()


def test_components_stay_bounded_for_out_of_range_inputs():
    result = _utility(failure_probability=1.0, uncertainty_score=3.0, dependency=7.0,
                      urgency=9.0, criticality=5.0)
    for value in (result.risk_component, result.uncertainty_component,
                  result.dependency_component, result.urgency_component):
        assert 0.0 <= value <= 1.0


def test_dependency_indicator_averages_only_known_parts():
    value, detail = dependency_indicator(
        schema_version_changed=True, protected_services=2, metadata_mismatch_count=None
    )
    assert value == pytest.approx((1.0 + 0.5) / 2)
    assert detail["unknown_components"] == ["metadata_mismatch"]


def test_dependency_indicator_is_none_when_nothing_is_known():
    value, _ = dependency_indicator(
        schema_version_changed=None, protected_services=None, metadata_mismatch_count=None
    )
    assert value is None


def test_urgency_is_bounded_and_marks_overdue_untested_backups():
    urgency = verification_urgency(
        staleness_hours=500, reference_hours=168, application_hours_since_verdict=None,
        maximum_deferral_hours=168, never_proven=True,
    )
    assert 0.0 <= urgency.urgency <= 1.0
    assert urgency.backup_urgency == 1.0
    assert urgency.overdue is True


def test_a_verified_backup_is_never_overdue():
    urgency = verification_urgency(
        staleness_hours=10_000, reference_hours=720, application_hours_since_verdict=1,
        maximum_deferral_hours=168, never_proven=False,
    )
    assert urgency.overdue is False


def test_application_with_no_verdict_is_maximally_urgent_at_application_level():
    urgency = verification_urgency(
        staleness_hours=0, reference_hours=168, application_hours_since_verdict=None,
        maximum_deferral_hours=168, never_proven=True,
    )
    assert urgency.application_urgency == 1.0
    assert urgency.backup_urgency == 0.0


def test_rule_findings_fire_only_on_known_inputs():
    fired = rule_findings(
        warning_count=2, previous_verification_unsuccessful=None, size_change_pct=None,
        object_count_decreased=None, schema_version_changed=None,
        application_recent_failure=None, deterministic_finding=None,
    )
    assert fired == (RULE_WARNINGS,)


def test_rule_score_is_bounded_and_weights_deterministic_findings():
    assert rule_score(()) == 0.0
    assert rule_score((RULE_DETERMINISTIC_FINDING,)) > rule_score((RULE_WARNINGS,))
    assert rule_score(RULES) == 1.0
