"""Scheduling strategies and budget-constrained selection.

Everything here is a pure function over :class:`SchedulingCandidate`
records. The same code ranks candidates in a live plan and in an offline
replay, which is what makes a comparison between strategies meaningful.

A candidate carries only what is knowable before a restore: no label, no
observed verification duration, no outcome. That is structural leakage
prevention: a strategy cannot read a field that does not exist.

Strategies
----------
RANDOM             seeded shuffle; the seed is recorded
NEWEST_FIRST       most recently created first
PERIODIC           longest since last verified (or since created) first
RULE_BASED         documented pre-test rules, no model
RISK_ONLY          failure_probability / estimated cost; no uncertainty,
                   no criticality, no urgency
UNCERTAINTY_AWARE  the proposed utility / estimated cost

Every strategy shares one selection rule. Overdue candidates (never proven,
waited past the maximum deferral) are considered first, then the strategy's
order, filling the budget greedily: a candidate that does not fit is
deferred with a reason and the scan continues, so a cheaper one further
down can still use the remaining budget. Greedy selection is transparent;
it is not claimed to be optimal. The optional 0/1 knapsack maximises the
same utility exactly under integerised costs.
"""
from __future__ import annotations

import math
import random
from dataclasses import dataclass, field
from typing import Any, Iterable, Sequence

from app.models.enums import (
    DECISION_DEFERRED,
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
from app.scheduling.scoring import (
    UtilityBreakdown,
    Weights,
    compute_utility,
    rule_score,
)

# Deferral reasons produced by selection.
DEFER_MAX_TESTS = "MAXIMUM_TESTS_REACHED"
DEFER_EXCEEDS_TOTAL_BUDGET = "EXCEEDS_TOTAL_BUDGET"
DEFER_INSUFFICIENT_BUDGET = "INSUFFICIENT_REMAINING_BUDGET"
DEFER_NOT_IN_OPTIMAL_SUBSET = "NOT_IN_OPTIMAL_SUBSET"

# Knapsack size guard: candidates x budget units x test slots.
KNAPSACK_MAX_OPERATIONS = 3_000_000
KNAPSACK_TARGET_UNITS = 2_000

RISK_ONLY_WEIGHTS = Weights(risk=1.0, uncertainty=0.0, dependency=0.0, urgency=0.0,
                            use_criticality=False)


class SelectionError(ValueError):
    """Raised for an invalid selection request."""


@dataclass(frozen=True)
class SchedulingCandidate:
    """Pre-test information about one candidate. Deliberately label-free."""

    candidate_id: str
    application_id: str | None
    estimated_cost_seconds: float
    age_hours: float | None
    staleness_hours: float | None
    never_verified: bool
    failure_probability: float | None
    uncertainty_score: float | None
    prediction_available: bool
    unfamiliar_input: bool
    criticality: float
    dependency_indicator: float | None
    urgency: float
    overdue: bool
    rule_findings: tuple[str, ...] = ()


@dataclass
class Ranked:
    candidate: SchedulingCandidate
    strategy_score: float | None
    utility: UtilityBreakdown | None
    position: int = 0


@dataclass
class Decision:
    candidate_id: str
    decision: str
    candidate_rank: int
    selection_rank: int | None
    strategy_score: float | None
    utility: UtilityBreakdown | None
    reasons: list[str] = field(default_factory=list)


@dataclass
class SelectionResult:
    strategy: str
    selection_method: str
    budget_seconds: float
    maximum_tests: int
    decisions: list[Decision]
    estimated_total_cost_seconds: float
    estimated_remaining_seconds: float
    notes: list[str] = field(default_factory=list)

    @property
    def selected_ids(self) -> list[str]:
        selected = [d for d in self.decisions if d.decision == DECISION_SELECTED]
        selected.sort(key=lambda d: d.selection_rank or 0)
        return [d.candidate_id for d in selected]

    def decision_for(self, candidate_id: str) -> Decision | None:
        for decision in self.decisions:
            if decision.candidate_id == candidate_id:
                return decision
        return None


def strategy_weights(strategy: str, configured: Weights) -> Weights | None:
    """The utility weights a strategy uses, or None for non-utility strategies."""
    if strategy == STRATEGY_RISK_ONLY:
        return RISK_ONLY_WEIGHTS
    if strategy == STRATEGY_UNCERTAINTY_AWARE:
        return configured.validate()
    return None


# ---------------------------------------------------------------------------
# Ranking
# ---------------------------------------------------------------------------


def _utility(candidate: SchedulingCandidate, weights: Weights) -> UtilityBreakdown:
    return compute_utility(
        weights=weights,
        failure_probability=candidate.failure_probability,
        prediction_available=candidate.prediction_available,
        uncertainty_score=candidate.uncertainty_score,
        unfamiliar_input=candidate.unfamiliar_input,
        criticality=candidate.criticality,
        dependency=candidate.dependency_indicator,
        urgency=candidate.urgency,
        estimated_cost_seconds=candidate.estimated_cost_seconds,
    )


def _staleness(candidate: SchedulingCandidate) -> float:
    if candidate.staleness_hours is None:
        return -1.0
    return float(candidate.staleness_hours)


def rank(
    strategy: str,
    candidates: Sequence[SchedulingCandidate],
    *,
    weights: Weights,
    seed: int | None = None,
) -> list[Ranked]:
    """Order candidates by one strategy, with deterministic tie-breaking.

    Every key ends in the candidate id, so two runs over the same input
    always produce the same order.
    """
    if strategy not in SCHEDULING_STRATEGIES:
        raise SelectionError(f"unknown scheduling strategy {strategy!r}")
    pool = sorted(candidates, key=lambda c: c.candidate_id)
    if len({c.candidate_id for c in pool}) != len(pool):
        raise SelectionError("candidate ids must be unique within one selection")
    for candidate in pool:
        cost = candidate.estimated_cost_seconds
        if not isinstance(cost, (int, float)) or not math.isfinite(cost) or cost <= 0:
            raise SelectionError(
                f"candidate {candidate.candidate_id} has invalid estimated cost {cost!r}"
            )

    ranked: list[Ranked]
    if strategy == STRATEGY_RANDOM:
        if seed is None:
            raise SelectionError("RANDOM requires a recorded seed")
        shuffled = list(pool)
        random.Random(seed).shuffle(shuffled)
        ranked = [Ranked(c, None, None) for c in shuffled]
    elif strategy == STRATEGY_NEWEST_FIRST:
        ranked = [
            Ranked(c, None, None)
            for c in sorted(
                pool,
                key=lambda c: (
                    c.age_hours is None,
                    c.age_hours if c.age_hours is not None else 0.0,
                    c.candidate_id,
                ),
            )
        ]
    elif strategy == STRATEGY_PERIODIC:
        ranked = [
            Ranked(c, round(_staleness(c), 6), None)
            for c in sorted(pool, key=lambda c: (-_staleness(c), c.candidate_id))
        ]
    elif strategy == STRATEGY_RULE_BASED:
        scored = [(c, rule_score(c.rule_findings)) for c in pool]
        scored.sort(key=lambda pair: (-pair[1], -_staleness(pair[0]), pair[0].candidate_id))
        ranked = [Ranked(c, score, None) for c, score in scored]
    else:
        active = strategy_weights(strategy, weights)
        assert active is not None
        scored_items: list[Ranked] = []
        unscored: list[Ranked] = []
        for candidate in pool:
            breakdown = _utility(candidate, active)
            if strategy == STRATEGY_RISK_ONLY and not (
                candidate.prediction_available and candidate.failure_probability is not None
            ):
                # Risk-only cannot rank what it cannot score. Unscored
                # candidates form a tier after every scored one; the overdue
                # rule still protects them from indefinite deferral.
                unscored.append(Ranked(candidate, None, breakdown))
            else:
                scored_items.append(Ranked(candidate, breakdown.priority, breakdown))
        scored_items.sort(
            key=lambda r: (
                -(r.strategy_score or 0.0),
                r.candidate.estimated_cost_seconds,
                r.candidate.candidate_id,
            )
        )
        unscored.sort(key=lambda r: (-_staleness(r.candidate), r.candidate.candidate_id))
        ranked = scored_items + unscored

    for position, item in enumerate(ranked, start=1):
        item.position = position
    return ranked


# ---------------------------------------------------------------------------
# Selection
# ---------------------------------------------------------------------------


def _validate_limits(budget_seconds: float, maximum_tests: int) -> None:
    if not isinstance(budget_seconds, (int, float)) or not math.isfinite(budget_seconds):
        raise SelectionError("budget must be a finite number of seconds")
    if budget_seconds <= 0:
        raise SelectionError("budget must be positive")
    if not isinstance(maximum_tests, int) or maximum_tests < 1:
        raise SelectionError("maximum tests must be a positive integer")


def _overdue_first(ranked: list[Ranked], enabled: bool) -> list[Ranked]:
    if not enabled:
        return list(ranked)
    overdue = [r for r in ranked if r.candidate.overdue]
    rest = [r for r in ranked if not r.candidate.overdue]
    return overdue + rest


def _greedy(
    ordered: Iterable[Ranked],
    *,
    budget_seconds: float,
    maximum_tests: int,
    remaining: float,
    selected_count: int,
    decisions: list[Decision],
) -> tuple[float, int]:
    for item in ordered:
        cost = float(item.candidate.estimated_cost_seconds)
        decision = Decision(
            candidate_id=item.candidate.candidate_id,
            decision=DECISION_DEFERRED,
            candidate_rank=item.position,
            selection_rank=None,
            strategy_score=item.strategy_score,
            utility=item.utility,
        )
        if selected_count >= maximum_tests:
            decision.reasons.append(DEFER_MAX_TESTS)
        elif cost > budget_seconds:
            decision.reasons.append(DEFER_EXCEEDS_TOTAL_BUDGET)
        elif cost > remaining:
            decision.reasons.append(DEFER_INSUFFICIENT_BUDGET)
        else:
            selected_count += 1
            remaining -= cost
            decision.decision = DECISION_SELECTED
            decision.selection_rank = selected_count
        decisions.append(decision)
    return remaining, selected_count


def _knapsack_subset(
    items: list[Ranked], *, budget_seconds: float, slots: int
) -> tuple[set[str] | None, str]:
    """Exact 0/1 knapsack on integerised costs. None when too large.

    Costs are rounded *up* to whole units and the budget *down*, so the
    chosen set can never exceed the real budget because of rounding.
    """
    if not items or slots <= 0 or budget_seconds <= 0:
        return set(), "empty"
    unit = max(1, math.ceil(budget_seconds / KNAPSACK_TARGET_UNITS))
    capacity = int(math.floor(budget_seconds / unit))
    weights = [max(1, math.ceil(float(i.candidate.estimated_cost_seconds) / unit - 1e-9))
               for i in items]
    values = [float(i.utility.utility if i.utility else 0.0) for i in items]
    n = len(items)
    count_bound = min(slots, n)
    use_count = count_bound < n
    operations = n * (capacity + 1) * (count_bound + 1 if use_count else 1)
    if operations > KNAPSACK_MAX_OPERATIONS:
        return None, (
            f"knapsack would need {operations} operations (limit "
            f"{KNAPSACK_MAX_OPERATIONS}); greedy selection was used instead"
        )

    if not use_count:
        best = [0.0] * (capacity + 1)
        keep = [bytearray(capacity + 1) for _ in range(n)]
        for index in range(n):
            w, v = weights[index], values[index]
            for cap in range(capacity, w - 1, -1):
                candidate = best[cap - w] + v
                if candidate > best[cap] + 1e-12:
                    best[cap] = candidate
                    keep[index][cap] = 1
        chosen: set[str] = set()
        cap = capacity
        for index in range(n - 1, -1, -1):
            if keep[index][cap]:
                chosen.add(items[index].candidate.candidate_id)
                cap -= weights[index]
        return chosen, f"exact knapsack, cost unit {unit}s, capacity {capacity} units"

    k_max = count_bound
    best2 = [[0.0] * (capacity + 1) for _ in range(k_max + 1)]
    keep2 = [[bytearray(capacity + 1) for _ in range(k_max + 1)] for _ in range(n)]
    for index in range(n):
        w, v = weights[index], values[index]
        for k in range(k_max, 0, -1):
            row, prev = best2[k], best2[k - 1]
            for cap in range(capacity, w - 1, -1):
                candidate = prev[cap - w] + v
                if candidate > row[cap] + 1e-12:
                    row[cap] = candidate
                    keep2[index][k][cap] = 1
    chosen = set()
    k, cap = k_max, capacity
    for index in range(n - 1, -1, -1):
        if k > 0 and keep2[index][k][cap]:
            chosen.add(items[index].candidate.candidate_id)
            cap -= weights[index]
            k -= 1
    return chosen, f"exact knapsack with test limit, cost unit {unit}s, capacity {capacity} units"


def select(
    ranked: list[Ranked],
    *,
    strategy: str,
    budget_seconds: float,
    maximum_tests: int,
    selection_method: str = SELECTION_GREEDY,
    overdue_first: bool = True,
) -> SelectionResult:
    """Choose candidates under the budget and test limit.

    The estimated total of the selected set never exceeds the budget. That
    is a planning guarantee about *estimates*; actual verification time can
    still overrun, and execution accounts for it separately.
    """
    _validate_limits(budget_seconds, maximum_tests)
    if selection_method not in (SELECTION_GREEDY, SELECTION_KNAPSACK):
        raise SelectionError(f"unknown selection method {selection_method!r}")
    notes: list[str] = []
    method = selection_method
    utility_strategy = strategy in (STRATEGY_RISK_ONLY, STRATEGY_UNCERTAINTY_AWARE)
    if method == SELECTION_KNAPSACK and not utility_strategy:
        notes.append(
            f"{strategy} has no utility to maximise, so its rank order was filled greedily"
        )
        method = SELECTION_GREEDY

    ordered = _overdue_first(ranked, overdue_first)
    decisions: list[Decision] = []
    remaining = float(budget_seconds)
    selected = 0

    if method == SELECTION_GREEDY:
        remaining, selected = _greedy(
            ordered,
            budget_seconds=float(budget_seconds),
            maximum_tests=maximum_tests,
            remaining=remaining,
            selected_count=0,
            decisions=decisions,
        )
    else:
        mandatory = [r for r in ordered if r.candidate.overdue] if overdue_first else []
        remaining, selected = _greedy(
            mandatory,
            budget_seconds=float(budget_seconds),
            maximum_tests=maximum_tests,
            remaining=remaining,
            selected_count=0,
            decisions=decisions,
        )
        mandatory_ids = {r.candidate.candidate_id for r in mandatory}
        rest = [r for r in ordered if r.candidate.candidate_id not in mandatory_ids]
        fitting = [r for r in rest if r.candidate.estimated_cost_seconds <= remaining]
        chosen, note = _knapsack_subset(
            fitting, budget_seconds=remaining, slots=maximum_tests - selected
        )
        notes.append(note)
        if chosen is None:
            method = SELECTION_GREEDY
            remaining, selected = _greedy(
                rest,
                budget_seconds=float(budget_seconds),
                maximum_tests=maximum_tests,
                remaining=remaining,
                selected_count=selected,
                decisions=decisions,
            )
        else:
            for item in rest:
                cost = float(item.candidate.estimated_cost_seconds)
                decision = Decision(
                    candidate_id=item.candidate.candidate_id,
                    decision=DECISION_DEFERRED,
                    candidate_rank=item.position,
                    selection_rank=None,
                    strategy_score=item.strategy_score,
                    utility=item.utility,
                )
                if item.candidate.candidate_id in chosen:
                    selected += 1
                    remaining -= cost
                    decision.decision = DECISION_SELECTED
                    decision.selection_rank = selected
                elif cost > budget_seconds:
                    decision.reasons.append(DEFER_EXCEEDS_TOTAL_BUDGET)
                elif cost > remaining:
                    decision.reasons.append(DEFER_INSUFFICIENT_BUDGET)
                elif selected >= maximum_tests:
                    decision.reasons.append(DEFER_MAX_TESTS)
                else:
                    decision.reasons.append(DEFER_NOT_IN_OPTIMAL_SUBSET)
                decisions.append(decision)

    total = round(float(budget_seconds) - remaining, 6)
    if total > budget_seconds + 1e-6:  # pragma: no cover - guarded above
        raise SelectionError("selection exceeded the budget; this is a defect")
    return SelectionResult(
        strategy=strategy,
        selection_method=method,
        budget_seconds=float(budget_seconds),
        maximum_tests=maximum_tests,
        decisions=decisions,
        estimated_total_cost_seconds=min(total, float(budget_seconds)),
        estimated_remaining_seconds=round(max(remaining, 0.0), 6),
        notes=notes,
    )


def run_strategy(
    strategy: str,
    candidates: Sequence[SchedulingCandidate],
    *,
    budget_seconds: float,
    maximum_tests: int,
    weights: Weights,
    seed: int | None = None,
    selection_method: str = SELECTION_GREEDY,
    overdue_first: bool = True,
) -> SelectionResult:
    """Rank then select. The single entry point used by planning and replay."""
    ranked = rank(strategy, candidates, weights=weights, seed=seed)
    return select(
        ranked,
        strategy=strategy,
        budget_seconds=budget_seconds,
        maximum_tests=maximum_tests,
        selection_method=selection_method,
        overdue_first=overdue_first,
    )


def describe_strategies() -> list[dict[str, Any]]:
    return [
        {"strategy": STRATEGY_RANDOM, "requires_model": False,
         "description": "Seeded random order; the seed is recorded with the plan."},
        {"strategy": STRATEGY_NEWEST_FIRST, "requires_model": False,
         "description": "Most recently created backups first."},
        {"strategy": STRATEGY_PERIODIC, "requires_model": False,
         "description": "Longest since last verified, or since created if never verified."},
        {"strategy": STRATEGY_RULE_BASED, "requires_model": False,
         "description": "Documented pre-test health rules; no model."},
        {"strategy": STRATEGY_RISK_ONLY, "requires_model": True,
         "description": "Predicted failure probability per estimated second; no "
         "uncertainty, criticality or urgency."},
        {"strategy": STRATEGY_UNCERTAINTY_AWARE, "requires_model": True,
         "description": "Proposed method: risk x criticality, uncertainty, dependency "
         "and urgency, per estimated second."},
    ]


__all__ = [
    "DEFER_EXCEEDS_TOTAL_BUDGET",
    "DEFER_INSUFFICIENT_BUDGET",
    "DEFER_MAX_TESTS",
    "DEFER_NOT_IN_OPTIMAL_SUBSET",
    "Decision",
    "Ranked",
    "SchedulingCandidate",
    "SelectionError",
    "SelectionResult",
    "describe_strategies",
    "rank",
    "run_strategy",
    "select",
    "strategy_weights",
]
