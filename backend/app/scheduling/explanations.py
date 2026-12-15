"""Deterministic explanations for scheduling decisions.

Every sentence comes from a fixed template filled with the decision's
actual inputs. No language model is involved, and no template asserts that
a backup is corrupted: a selection explains why a backup deserves testing,
and a deferral explains why it was not tested *this time*.

A reason that depends on the model (risk, uncertainty, unfamiliar input)
is only emitted when the plan's actual strategy used the model, so a
fallback plan can never read as an AI-generated one.
"""
from __future__ import annotations

from typing import Any

from app.models.enums import (
    DECISION_DEFERRED,
    DECISION_EXCLUDED,
    DECISION_SELECTED,
    ML_STRATEGIES,
    STRATEGY_PERIODIC,
    STRATEGY_RULE_BASED,
    STRATEGY_UNCERTAINTY_AWARE,
)

HIGH_RISK = "HIGH_PREDICTED_RISK"
HIGH_UNCERTAINTY = "HIGH_UNCERTAINTY"
HIGH_CRITICALITY = "HIGH_APPLICATION_CRITICALITY"
DEPENDENCY_PRESENT = "DEPENDENCY_INDICATORS_PRESENT"
OVERDUE = "VERIFICATION_OVERDUE"
LOW_COST = "LOW_ESTIMATED_COST"
FITS_BUDGET = "FITS_REMAINING_BUDGET"
PREDICTION_UNAVAILABLE = "PREDICTION_UNAVAILABLE"
UNFAMILIAR_INPUT = "UNFAMILIAR_INPUT"
FALLBACK_USED = "FALLBACK_STRATEGY_USED"
RULE_FINDINGS = "PRE_TEST_RULE_FINDINGS"
RANKED = "RANKED_BY_STRATEGY"

# Explanation thresholds. They decide only which sentences are shown; they
# play no part in ranking.
HIGH_RISK_PROBABILITY = 0.5
HIGH_UNCERTAINTY_SCORE = 0.5
HIGH_CRITICALITY_WEIGHT = 0.75
DEPENDENCY_THRESHOLD = 0.5

TEMPLATES: dict[str, str] = {
    HIGH_RISK: "Predicted restore-failure probability is {probability:.2f}.",
    HIGH_UNCERTAINTY: "Model uncertainty is high ({uncertainty:.2f}); testing would resolve it.",
    HIGH_CRITICALITY: "Business-critical application (criticality {criticality_label}).",
    DEPENDENCY_PRESENT: "Dependency indicators present (indicator {dependency:.2f}).",
    OVERDUE: "Never proven recoverable and waiting longer than the maximum deferral.",
    LOW_COST: "Estimated verification cost ({cost:.0f}s) is below the pool median.",
    FITS_BUDGET: "Fits the remaining verification budget.",
    PREDICTION_UNAVAILABLE: "No usable prediction ({prediction_status}). As an exploration "
    "heuristic it is ranked as maximally uncertain rather than as low risk; this is not a "
    "model-estimated uncertainty, and its stored probability and uncertainty stay empty.",
    UNFAMILIAR_INPUT: "Input is unlike the model's training data; this raises testing "
    "priority and is not evidence of failure.",
    FALLBACK_USED: "Ranked by the {actual_strategy} fallback because {fallback_reason}.",
    RULE_FINDINGS: "Pre-test rules fired: {rules}.",
    RANKED: "Ranked {candidate_rank} of {pool_size} by {actual_strategy}.",
    "NEVER_VERIFIED": "This backup has never been verified.",
    "STALE_VERIFICATION_EVIDENCE": "Its last successful verification is older than the "
    "retest interval.",
    "RETEST_AFTER_FAILURE": "Its last verification failed; the retest interval has elapsed.",
    "RETEST_AFTER_INCONCLUSIVE": "Its last verification was inconclusive; the retest "
    "interval has elapsed.",
    "INSUFFICIENT_REMAINING_BUDGET": "Deferred: its estimated cost ({cost:.0f}s) exceeds "
    "the budget left after higher-ranked selections.",
    "EXCEEDS_TOTAL_BUDGET": "Deferred: its estimated cost ({cost:.0f}s) exceeds the whole "
    "budget ({budget:.0f}s).",
    "MAXIMUM_TESTS_REACHED": "Deferred: the plan already holds its maximum number of tests.",
    "NOT_IN_OPTIMAL_SUBSET": "Deferred: the knapsack solution achieved more total utility "
    "without it.",
    "BACKUP_NOT_COMPLETED": "Excluded: the backup is not COMPLETED.",
    "NO_MANIFEST_REFERENCE": "Excluded: no manifest is recorded, so there is no complete "
    "package.",
    "APPLICATION_NOT_REGISTERED": "Excluded: its application is not registered.",
    "RESEARCH_FIXTURE": "Excluded: a disposable research fixture, never part of an "
    "operational plan.",
    "RESEARCH_WORKLOAD_BACKUP": "Excluded: a research workload backup; this policy does "
    "not include research backups.",
    "CURRENTLY_VERIFYING": "Excluded: a verification is already in progress.",
    "RESERVED_BY_ACTIVE_PLAN": "Excluded: reserved by another approved or running plan.",
    "RECENTLY_VERIFIED": "Excluded: verified within the retest interval.",
    "FAILED_RETEST_NOT_DUE": "Excluded: failed recently; the retest interval has not "
    "elapsed.",
    "INCONCLUSIVE_RETEST_NOT_DUE": "Excluded: inconclusive recently; the retest interval "
    "has not elapsed.",
    "CANDIDATE_LIMIT_REACHED": "Excluded: the candidate pool limit was reached; more "
    "stale candidates were kept.",
}

SELECTED_DISCLAIMER = (
    "Selection is a reason to test this backup. It is not evidence that the backup "
    "is corrupted or unrecoverable."
)
DEFERRED_DISCLAIMER = (
    "Deferral is not evidence that the backup is healthy or low risk; it may simply "
    "not fit this budget window."
)


def _render(code: str, values: dict[str, Any]) -> str:
    template = TEMPLATES.get(code)
    if template is None:
        return code.replace("_", " ").capitalize() + "."
    try:
        return template.format(**values)
    except (KeyError, ValueError, TypeError):
        return code.replace("_", " ").capitalize() + "."


def explain(
    *,
    backup_id: str,
    decision: str,
    actual_strategy: str,
    fallback_reason: str | None,
    inputs: dict[str, Any],
    selection_reasons: list[str],
    eligibility_reasons: list[str],
    exclusion_reasons: list[str],
    candidate_rank: int | None,
    pool_size: int,
    pool_median_cost: float | None,
    budget_seconds: float,
) -> dict[str, Any]:
    """Build the structured explanation stored on a plan item."""
    codes: list[str] = []
    model_used = actual_strategy in ML_STRATEGIES
    probability = inputs.get("failure_probability")
    uncertainty = inputs.get("uncertainty_score")
    criticality = inputs.get("application_criticality")
    dependency = inputs.get("dependency_indicator")
    cost = inputs.get("estimated_cost_seconds")
    prediction_status = inputs.get("prediction_status")

    if decision == DECISION_EXCLUDED:
        codes.extend(exclusion_reasons)
    else:
        codes.extend(eligibility_reasons)
        if fallback_reason:
            codes.append(FALLBACK_USED)
        if model_used:
            if probability is not None and probability >= HIGH_RISK_PROBABILITY:
                codes.append(HIGH_RISK)
            if (
                actual_strategy == STRATEGY_UNCERTAINTY_AWARE
                and uncertainty is not None
                and uncertainty >= HIGH_UNCERTAINTY_SCORE
            ):
                codes.append(HIGH_UNCERTAINTY)
            if probability is None:
                codes.append(PREDICTION_UNAVAILABLE)
            if inputs.get("unfamiliar_input"):
                codes.append(UNFAMILIAR_INPUT)
        if actual_strategy == STRATEGY_UNCERTAINTY_AWARE:
            if criticality is not None and criticality >= HIGH_CRITICALITY_WEIGHT:
                codes.append(HIGH_CRITICALITY)
            if dependency is not None and dependency >= DEPENDENCY_THRESHOLD:
                codes.append(DEPENDENCY_PRESENT)
        if actual_strategy == STRATEGY_RULE_BASED and inputs.get("rule_findings"):
            codes.append(RULE_FINDINGS)
        if inputs.get("overdue"):
            codes.append(OVERDUE)
        if (
            actual_strategy in (*ML_STRATEGIES, STRATEGY_PERIODIC, STRATEGY_RULE_BASED)
            and cost is not None
            and pool_median_cost is not None
            and cost < pool_median_cost
        ):
            codes.append(LOW_COST)
        codes.append(RANKED)
        if decision == DECISION_SELECTED:
            codes.append(FITS_BUDGET)
        else:
            codes.extend(selection_reasons)

    values = {
        "probability": probability if probability is not None else 0.0,
        "uncertainty": uncertainty if uncertainty is not None else 0.0,
        "criticality_label": inputs.get("criticality_label") or "unknown",
        "dependency": dependency if dependency is not None else 0.0,
        "cost": cost if cost is not None else 0.0,
        "budget": budget_seconds,
        "prediction_status": prediction_status or "not available",
        "actual_strategy": actual_strategy,
        "fallback_reason": (fallback_reason or "").rstrip("."),
        "rules": ", ".join(inputs.get("rule_findings") or []) or "none",
        "candidate_rank": candidate_rank if candidate_rank is not None else "-",
        "pool_size": pool_size,
    }
    deduplicated = list(dict.fromkeys(codes))
    reasons = [{"code": code, "text": _render(code, values)} for code in deduplicated]
    disclaimer = None
    if decision == DECISION_SELECTED:
        disclaimer = SELECTED_DISCLAIMER
    elif decision == DECISION_DEFERRED:
        disclaimer = DEFERRED_DISCLAIMER
    return {
        "backup_id": backup_id,
        "decision": decision,
        "strategy": actual_strategy,
        "model_used": model_used,
        "failure_probability": probability if model_used else None,
        "uncertainty_score": uncertainty if model_used else None,
        "application_criticality": criticality,
        "estimated_cost_seconds": cost,
        "priority_score": inputs.get("priority_score"),
        "reasons": reasons,
        "disclaimer": disclaimer,
    }


__all__ = [
    "DEFERRED_DISCLAIMER",
    "SELECTED_DISCLAIMER",
    "TEMPLATES",
    "explain",
]
