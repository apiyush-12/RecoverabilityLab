"""Scheduling strategies and budget-constrained selection.

Pure-function tests over hand-built candidates. The properties that matter
most: the estimated budget is never exceeded, every strategy is
deterministic for a given input, ties break the same way every time, and a
candidate carries nothing a strategy could use to cheat.
"""
from __future__ import annotations

import dataclasses
import random

import pytest

from app.models.enums import (
    DECISION_SELECTED,
    SELECTION_GREEDY,
    SELECTION_KNAPSACK,
    STRATEGY_NEWEST_FIRST,
    STRATEGY_PERIODIC,
    STRATEGY_RANDOM,
    STRATEGY_RISK_ONLY,
    STRATEGY_RULE_BASED,
    STRATEGY_UNCERTAINTY_AWARE,
    SCHEDULING_STRATEGIES,
)
from app.scheduling.algorithms import (
    DEFER_EXCEEDS_TOTAL_BUDGET,
    DEFER_INSUFFICIENT_BUDGET,
    DEFER_MAX_TESTS,
    SchedulingCandidate,
    SelectionError,
    rank,
    run_strategy,
)
from app.scheduling.scoring import RULE_SCHEMA_CHANGED, RULE_WARNINGS, Weights
from tests.scheduling_helpers import candidate

WEIGHTS = Weights(1.0, 0.5, 0.25, 0.25)


def _run(strategy, candidates, budget=1000.0, tests=10, **kwargs):
    return run_strategy(strategy, candidates, budget_seconds=budget, maximum_tests=tests,
                        weights=kwargs.pop("weights", WEIGHTS), seed=kwargs.pop("seed", 7),
                        **kwargs)


def test_candidates_carry_no_outcome_fields():
    """Structural leakage prevention: there is no label to read."""
    names = {f.name for f in dataclasses.fields(SchedulingCandidate)}
    for forbidden in ("label", "outcome", "verification_status", "actual_cost_seconds",
                      "observed_cost_seconds", "restore_failed"):
        assert forbidden not in names


def test_random_is_reproducible_for_a_seed_and_varies_across_seeds():
    pool = [candidate(f"B{i:02d}") for i in range(12)]
    first = [r.candidate.candidate_id for r in rank(STRATEGY_RANDOM, pool, weights=WEIGHTS, seed=3)]
    again = [r.candidate.candidate_id for r in rank(STRATEGY_RANDOM, pool, weights=WEIGHTS, seed=3)]
    other = [r.candidate.candidate_id for r in rank(STRATEGY_RANDOM, pool, weights=WEIGHTS, seed=4)]
    assert first == again
    assert first != other


def test_random_requires_a_seed():
    with pytest.raises(SelectionError):
        rank(STRATEGY_RANDOM, [candidate("A")], weights=WEIGHTS, seed=None)


def test_newest_first_orders_by_age():
    pool = [candidate("old", age_hours=50), candidate("new", age_hours=1),
            candidate("mid", age_hours=10)]
    order = [r.candidate.candidate_id for r in rank(STRATEGY_NEWEST_FIRST, pool, weights=WEIGHTS)]
    assert order == ["new", "mid", "old"]


def test_periodic_orders_by_staleness():
    pool = [candidate("fresh", staleness_hours=2), candidate("stale", staleness_hours=900),
            candidate("mid", staleness_hours=100)]
    order = [r.candidate.candidate_id for r in rank(STRATEGY_PERIODIC, pool, weights=WEIGHTS)]
    assert order == ["stale", "mid", "fresh"]


def test_rule_based_uses_rules_and_never_the_model():
    pool = [
        candidate("rules", rule_findings=(RULE_WARNINGS, RULE_SCHEMA_CHANGED),
                  failure_probability=0.01),
        candidate("risky", rule_findings=(), failure_probability=0.99),
    ]
    order = [r.candidate.candidate_id for r in rank(STRATEGY_RULE_BASED, pool, weights=WEIGHTS)]
    assert order == ["rules", "risky"]


def test_risk_only_ignores_uncertainty_criticality_and_urgency():
    pool = [
        candidate("risky", failure_probability=0.6, uncertainty_score=0.0, criticality=0.25,
                  urgency=0.0),
        candidate("uncertain", failure_probability=0.5, uncertainty_score=1.0, criticality=1.0,
                  urgency=1.0),
    ]
    order = [r.candidate.candidate_id for r in rank(STRATEGY_RISK_ONLY, pool, weights=WEIGHTS)]
    assert order == ["risky", "uncertain"]


def test_uncertainty_aware_promotes_uncertain_candidates():
    pool = [
        candidate("risky", failure_probability=0.6, uncertainty_score=0.0),
        candidate("uncertain", failure_probability=0.5, uncertainty_score=1.0),
    ]
    order = [r.candidate.candidate_id
             for r in rank(STRATEGY_UNCERTAINTY_AWARE, pool, weights=WEIGHTS)]
    assert order == ["uncertain", "risky"]


def test_cost_is_part_of_utility_ranking():
    pool = [candidate("cheap", estimated_cost_seconds=50.0),
            candidate("dear", estimated_cost_seconds=500.0)]
    for strategy in (STRATEGY_RISK_ONLY, STRATEGY_UNCERTAINTY_AWARE):
        order = [r.candidate.candidate_id for r in rank(strategy, pool, weights=WEIGHTS)]
        assert order == ["cheap", "dear"]


def test_ties_break_deterministically_by_cost_then_id():
    pool = [candidate("C"), candidate("A"), candidate("B")]
    for strategy in SCHEDULING_STRATEGIES:
        first = [r.candidate.candidate_id for r in rank(strategy, pool, weights=WEIGHTS, seed=1)]
        reversed_pool = list(reversed(pool))
        second = [r.candidate.candidate_id
                  for r in rank(strategy, reversed_pool, weights=WEIGHTS, seed=1)]
        assert first == second
    order = [r.candidate.candidate_id
             for r in rank(STRATEGY_UNCERTAINTY_AWARE, pool, weights=WEIGHTS)]
    assert order == ["A", "B", "C"]


def test_risk_only_puts_unscored_candidates_after_scored_ones():
    pool = [candidate("unscored", failure_probability=None, prediction_available=False,
                      staleness_hours=999),
            candidate("scored", failure_probability=0.01)]
    order = [r.candidate.candidate_id for r in rank(STRATEGY_RISK_ONLY, pool, weights=WEIGHTS)]
    assert order == ["scored", "unscored"]


def test_uncertainty_aware_does_not_bury_unscored_candidates():
    """Unknown is maximally uncertain, not low risk."""
    pool = [candidate("unscored", failure_probability=None, prediction_available=False),
            candidate("scored", failure_probability=0.1, uncertainty_score=0.0)]
    order = [r.candidate.candidate_id
             for r in rank(STRATEGY_UNCERTAINTY_AWARE, pool, weights=WEIGHTS)]
    assert order[0] == "unscored"


@pytest.mark.parametrize("strategy", SCHEDULING_STRATEGIES)
@pytest.mark.parametrize("method", [SELECTION_GREEDY, SELECTION_KNAPSACK])
def test_estimated_budget_is_never_exceeded(strategy, method):
    rng = random.Random(11)
    for trial in range(15):
        pool = [
            candidate(f"B{trial}-{i}", estimated_cost_seconds=round(rng.uniform(30, 700), 1),
                      failure_probability=rng.random(), uncertainty_score=rng.random(),
                      overdue=rng.random() < 0.1)
            for i in range(rng.randint(0, 15))
        ]
        budget = rng.uniform(60, 2500)
        result = _run(strategy, pool, budget=budget, tests=rng.randint(1, 8),
                      selection_method=method)
        chosen = sum(c.estimated_cost_seconds for c in pool if c.candidate_id in
                     result.selected_ids)
        assert chosen <= budget + 1e-6
        assert result.estimated_total_cost_seconds == pytest.approx(chosen)
        assert len(result.selected_ids) <= result.maximum_tests


def test_empty_pool_yields_an_empty_selection():
    result = _run(STRATEGY_UNCERTAINTY_AWARE, [])
    assert result.selected_ids == []
    assert result.estimated_total_cost_seconds == 0.0
    assert result.estimated_remaining_seconds == 1000.0


def test_oversized_candidate_is_deferred_with_its_reason():
    result = _run(STRATEGY_PERIODIC, [candidate("huge", estimated_cost_seconds=5000.0)],
                  budget=1000.0)
    decision = result.decision_for("huge")
    assert decision.decision != DECISION_SELECTED
    assert decision.reasons == [DEFER_EXCEEDS_TOTAL_BUDGET]


def test_greedy_keeps_scanning_after_a_candidate_does_not_fit():
    pool = [
        candidate("first", estimated_cost_seconds=600, staleness_hours=300),
        candidate("second", estimated_cost_seconds=600, staleness_hours=200),
        candidate("third", estimated_cost_seconds=300, staleness_hours=100),
    ]
    result = _run(STRATEGY_PERIODIC, pool, budget=1000.0)
    assert result.selected_ids == ["first", "third"]
    assert result.decision_for("second").reasons == [DEFER_INSUFFICIENT_BUDGET]


def test_maximum_tests_limits_the_selection():
    pool = [candidate(f"B{i}", estimated_cost_seconds=10) for i in range(5)]
    result = _run(STRATEGY_NEWEST_FIRST, pool, budget=1000.0, tests=2)
    assert len(result.selected_ids) == 2
    deferred = [d for d in result.decisions if d.decision != DECISION_SELECTED]
    assert all(d.reasons == [DEFER_MAX_TESTS] for d in deferred)


def test_selected_order_follows_rank():
    pool = [candidate(f"B{i}", staleness_hours=float(i)) for i in range(4)]
    result = _run(STRATEGY_PERIODIC, pool)
    assert result.selected_ids == ["B3", "B2", "B1", "B0"]
    ranks = [result.decision_for(i).selection_rank for i in result.selected_ids]
    assert ranks == [1, 2, 3, 4]


def test_overdue_candidates_are_considered_first_by_every_strategy():
    pool = [candidate("overdue", overdue=True, failure_probability=0.0, uncertainty_score=0.0,
                      age_hours=900, staleness_hours=1, rule_findings=()),
            candidate("other", failure_probability=0.9, age_hours=1, staleness_hours=500,
                      rule_findings=(RULE_WARNINGS,))]
    for strategy in SCHEDULING_STRATEGIES:
        result = _run(strategy, pool, budget=100.0, tests=1)
        assert result.selected_ids == ["overdue"], strategy


def test_knapsack_finds_more_utility_than_greedy_where_greedy_is_suboptimal():
    """Greedy takes the best ratio first and strands budget; knapsack does not."""
    pool = [
        candidate("A", estimated_cost_seconds=60, failure_probability=0.9),
        candidate("B", estimated_cost_seconds=50, failure_probability=0.55),
        candidate("C", estimated_cost_seconds=50, failure_probability=0.55),
    ]
    greedy = _run(STRATEGY_RISK_ONLY, pool, budget=100.0)
    knapsack = _run(STRATEGY_RISK_ONLY, pool, budget=100.0, selection_method=SELECTION_KNAPSACK)

    def total(result):
        return sum(d.utility.utility for d in result.decisions if d.decision == DECISION_SELECTED)

    assert greedy.selected_ids == ["A"]
    assert sorted(knapsack.selected_ids) == ["B", "C"]
    assert total(knapsack) > total(greedy)
    assert knapsack.estimated_total_cost_seconds <= 100.0


def test_knapsack_rounding_never_overruns():
    """Costs round up and the budget down, so 3 x 33.4s cannot fit in 100s."""
    pool = [candidate(f"B{i}", estimated_cost_seconds=33.4) for i in range(3)]
    result = _run(STRATEGY_UNCERTAINTY_AWARE, pool, budget=100.0,
                  selection_method=SELECTION_KNAPSACK)
    assert result.estimated_total_cost_seconds <= 100.0
    assert len(result.selected_ids) == 2


def test_knapsack_falls_back_to_rank_order_for_non_utility_strategies():
    result = _run(STRATEGY_PERIODIC, [candidate("A")], selection_method=SELECTION_KNAPSACK)
    assert result.selection_method == SELECTION_GREEDY
    assert result.notes


@pytest.mark.parametrize("cost", [0.0, -5.0, float("nan"), float("inf")])
def test_invalid_costs_are_refused(cost):
    with pytest.raises(SelectionError):
        _run(STRATEGY_PERIODIC, [candidate("A", estimated_cost_seconds=cost)])


@pytest.mark.parametrize("budget, tests", [(0, 1), (-1, 1), (float("inf"), 1), (100, 0)])
def test_invalid_limits_are_refused(budget, tests):
    with pytest.raises(SelectionError):
        _run(STRATEGY_PERIODIC, [candidate("A")], budget=budget, tests=tests)


def test_duplicate_candidate_ids_are_refused():
    with pytest.raises(SelectionError):
        _run(STRATEGY_PERIODIC, [candidate("A"), candidate("A")])
