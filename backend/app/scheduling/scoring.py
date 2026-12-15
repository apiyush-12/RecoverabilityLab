"""Scheduling inputs and the proposed utility function.

Every component here is bounded to [0, 1] and documented, so the weighted
sum means the same thing in a live plan and in an offline replay. The
formula is the project's research hypothesis, not a proven optimum:

    risk_component        = failure_probability * application_criticality
    uncertainty_component = uncertainty_score (see effective_uncertainty)
    dependency_component  = dependency_indicator (unknown contributes 0)
    urgency_component     = verification_urgency

    utility  = w_risk * risk + w_unc * uncertainty + w_dep * dependency
               + w_urg * urgency
    priority = utility / max(estimated_cost_seconds, MIN_COST_SECONDS)

Weights are not normalised before use. Scaling every weight by the same
positive constant does not change the ranking, so normalisation would be
cosmetic; the normalised weights are reported alongside for readability.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

# A hard floor under any cost used as a divisor.
MIN_COST_SECONDS = 1.0

# Business impact, not failure likelihood. The application schema has four
# levels, so the suggested LOW/MEDIUM/HIGH scale is extended evenly.
CRITICALITY_WEIGHTS: dict[str, float] = {
    "low": 0.25,
    "medium": 0.5,
    "high": 0.75,
    "critical": 1.0,
}
# Documented missing-data policy: an unknown criticality is treated as
# medium and flagged, rather than as either extreme.
UNKNOWN_CRITICALITY_WEIGHT = 0.5

# An unscored or uncertainty-less candidate is treated as maximally
# uncertain: "we do not know" is the strongest case for testing. This is an
# exploration heuristic applied to the utility only; it is never stored or
# reported as a model-estimated uncertainty.
UNKNOWN_UNCERTAINTY = 1.0
# An input flagged as unlike the training data is at least this uncertain.
UNFAMILIAR_INPUT_UNCERTAINTY_FLOOR = 0.5
UNFAMILIAR_INPUT_FLAGS = frozenset(
    {"UNSEEN_CATEGORY", "NUMERIC_OUT_OF_TRAINING_RANGE", "MANY_MISSING_FEATURES"}
)

# Urgency mixes this backup's staleness with its application's.
BACKUP_URGENCY_SHARE = 0.75
APPLICATION_URGENCY_SHARE = 0.25


class ScoringError(ValueError):
    """Raised when an input would make a score non-finite or out of range."""


def _finite(value: float, name: str) -> float:
    if value is None or not isinstance(value, (int, float)) or isinstance(value, bool):
        raise ScoringError(f"{name} must be a number, got {value!r}")
    if not math.isfinite(float(value)):
        raise ScoringError(f"{name} must be finite, got {value!r}")
    return float(value)


def clamp01(value: float) -> float:
    return min(1.0, max(0.0, float(value)))


# ---------------------------------------------------------------------------
# Criticality
# ---------------------------------------------------------------------------


def normalise_criticality(label: str | None) -> tuple[float, bool]:
    """Map a criticality label to [0, 1]. Returns (weight, known)."""
    if label is None:
        return UNKNOWN_CRITICALITY_WEIGHT, False
    weight = CRITICALITY_WEIGHTS.get(str(label).strip().lower())
    if weight is None:
        return UNKNOWN_CRITICALITY_WEIGHT, False
    return weight, True


# ---------------------------------------------------------------------------
# Dependency indicator
# ---------------------------------------------------------------------------


def dependency_indicator(
    *,
    schema_version_changed: bool | None,
    protected_services: int | float | None,
    metadata_mismatch_count: int | float | None,
) -> tuple[float | None, dict[str, Any]]:
    """Mean of the dependency sub-indicators that are actually known.

    * schema change against the previous backup: 1 if changed, 0 if not;
    * pre-restore metadata disagreements: 0, 0.5, then 1 for two or more;
    * protected services: 1 service 0, 2 services 0.5, 3 or more 1.

    Unknown sub-indicators are left out of the mean rather than guessed. If
    none is known the indicator is None, and the utility gives it no weight.
    This is an indicator of structural exposure, not a failure probability.
    """
    parts: dict[str, float] = {}
    if schema_version_changed is not None:
        parts["schema_version_changed"] = 1.0 if schema_version_changed else 0.0
    if metadata_mismatch_count is not None:
        count = _finite(metadata_mismatch_count, "metadata_mismatch_count")
        parts["metadata_mismatch"] = clamp01(max(count, 0.0) / 2.0)
    if protected_services is not None:
        services = _finite(protected_services, "protected_services")
        parts["protected_services"] = clamp01((min(max(services, 1.0), 3.0) - 1.0) / 2.0)
    detail: dict[str, Any] = {
        "known_components": parts,
        "unknown_components": sorted(
            {"schema_version_changed", "metadata_mismatch", "protected_services"} - set(parts)
        ),
    }
    if not parts:
        return None, detail
    return round(sum(parts.values()) / len(parts), 6), detail


# ---------------------------------------------------------------------------
# Urgency
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Urgency:
    urgency: float
    backup_urgency: float
    application_urgency: float
    overdue: bool


def verification_urgency(
    *,
    staleness_hours: float | None,
    reference_hours: float,
    application_hours_since_verdict: float | None,
    maximum_deferral_hours: float,
    never_proven: bool,
) -> Urgency:
    """Bounded urgency in [0, 1]; separate from failure probability.

    ``staleness_hours`` is the time since this backup was last verified, or
    since it was created if it never was. ``reference_hours`` is the retest
    interval that applies to its current state (the maximum deferral for an
    untested backup). An application with no verdict at all is maximally
    urgent at the application level: nothing about it has been proven.

    ``overdue`` marks a backup that has never been proven recoverable and
    has waited at least ``maximum_deferral_hours``. Overdue candidates are
    considered first by every strategy, which is the anti-starvation rule.
    """
    reference = max(_finite(reference_hours, "reference_hours"), 1e-6)
    deferral = max(_finite(maximum_deferral_hours, "maximum_deferral_hours"), 1e-6)
    staleness = 0.0 if staleness_hours is None else max(0.0, _finite(staleness_hours, "staleness"))
    backup_urgency = clamp01(staleness / reference)
    if application_hours_since_verdict is None:
        application_urgency = 1.0
    else:
        application_urgency = clamp01(
            max(0.0, _finite(application_hours_since_verdict, "application_hours")) / deferral
        )
    urgency = clamp01(
        BACKUP_URGENCY_SHARE * backup_urgency + APPLICATION_URGENCY_SHARE * application_urgency
    )
    overdue = bool(never_proven and staleness >= deferral)
    return Urgency(
        urgency=round(urgency, 6),
        backup_urgency=round(backup_urgency, 6),
        application_urgency=round(application_urgency, 6),
        overdue=overdue,
    )


# ---------------------------------------------------------------------------
# Utility
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Weights:
    risk: float
    uncertainty: float
    dependency: float
    urgency: float
    # False for risk-only and risk-plus-uncertainty variants, which must not
    # silently include application context.
    use_criticality: bool = True

    def validate(self) -> "Weights":
        for name in ("risk", "uncertainty", "dependency", "urgency"):
            value = _finite(getattr(self, name), f"{name}_weight")
            if value < 0:
                raise ScoringError(f"{name}_weight must be nonnegative, got {value}")
        return self

    def total(self) -> float:
        return self.risk + self.uncertainty + self.dependency + self.urgency

    def normalised(self) -> dict[str, float]:
        total = self.total()
        if total <= 0:
            return {"risk": 0.0, "uncertainty": 0.0, "dependency": 0.0, "urgency": 0.0}
        return {
            "risk": round(self.risk / total, 6),
            "uncertainty": round(self.uncertainty / total, 6),
            "dependency": round(self.dependency / total, 6),
            "urgency": round(self.urgency / total, 6),
        }

    def as_dict(self) -> dict[str, Any]:
        return {
            "risk": self.risk,
            "uncertainty": self.uncertainty,
            "dependency": self.dependency,
            "urgency": self.urgency,
            "use_criticality": self.use_criticality,
            "normalised": self.normalised(),
        }


@dataclass(frozen=True)
class UtilityBreakdown:
    risk_component: float
    uncertainty_component: float
    dependency_component: float
    urgency_component: float
    utility: float
    priority: float
    flags: tuple[str, ...]


def effective_uncertainty(
    *,
    prediction_available: bool,
    uncertainty_score: float | None,
    unfamiliar_input: bool,
) -> tuple[float, tuple[str, ...]]:
    """The uncertainty value the utility uses, and why.

    Documented policy: no prediction, or a prediction without an uncertainty
    estimate, is treated as maximally uncertain. An unfamiliar input is at
    least moderately uncertain. Neither is a claim that the backup is bad.
    """
    flags: list[str] = []
    if not prediction_available:
        flags.append("PREDICTION_UNAVAILABLE_TREATED_AS_MAX_UNCERTAINTY")
        value = UNKNOWN_UNCERTAINTY
    elif uncertainty_score is None:
        flags.append("UNCERTAINTY_UNAVAILABLE_TREATED_AS_MAX")
        value = UNKNOWN_UNCERTAINTY
    else:
        value = clamp01(_finite(uncertainty_score, "uncertainty_score"))
    if unfamiliar_input and value < UNFAMILIAR_INPUT_UNCERTAINTY_FLOOR:
        flags.append("UNFAMILIAR_INPUT_UNCERTAINTY_FLOOR")
        value = UNFAMILIAR_INPUT_UNCERTAINTY_FLOOR
    return value, tuple(flags)


def compute_utility(
    *,
    weights: Weights,
    failure_probability: float | None,
    prediction_available: bool,
    uncertainty_score: float | None,
    unfamiliar_input: bool,
    criticality: float,
    dependency: float | None,
    urgency: float,
    estimated_cost_seconds: float,
) -> UtilityBreakdown:
    """Apply the documented formula, with safe missing-value handling.

    A missing failure probability contributes nothing to the risk term. It
    is not replaced with zero silently: the PREDICTION_UNAVAILABLE flag is
    raised, and the uncertainty term carries the candidate instead.
    """
    weights.validate()
    flags: list[str] = []
    crit = clamp01(_finite(criticality, "criticality")) if weights.use_criticality else 1.0
    if prediction_available and failure_probability is not None:
        risk = clamp01(_finite(failure_probability, "failure_probability")) * crit
    else:
        risk = 0.0
        flags.append("PREDICTION_UNAVAILABLE")
    uncertainty, uncertainty_flags = effective_uncertainty(
        prediction_available=prediction_available and failure_probability is not None,
        uncertainty_score=uncertainty_score,
        unfamiliar_input=unfamiliar_input,
    )
    flags.extend(uncertainty_flags)
    if dependency is None:
        dep = 0.0
        flags.append("DEPENDENCY_UNKNOWN")
    else:
        dep = clamp01(_finite(dependency, "dependency"))
    urg = clamp01(_finite(urgency, "urgency"))
    cost = max(_finite(estimated_cost_seconds, "estimated_cost_seconds"), MIN_COST_SECONDS)

    utility = (
        weights.risk * risk
        + weights.uncertainty * uncertainty
        + weights.dependency * dep
        + weights.urgency * urg
    )
    priority = utility / cost
    if not (math.isfinite(utility) and math.isfinite(priority)):
        raise ScoringError("utility computation produced a non-finite value")
    return UtilityBreakdown(
        risk_component=round(risk, 6),
        uncertainty_component=round(uncertainty, 6),
        dependency_component=round(dep, 6),
        urgency_component=round(urg, 6),
        utility=round(utility, 9),
        priority=round(priority, 12),
        flags=tuple(flags),
    )


# ---------------------------------------------------------------------------
# Pre-test rule findings (RULE_BASED baseline)
# ---------------------------------------------------------------------------

RULE_WARNINGS = "WARNINGS_RECORDED"
RULE_PREVIOUS_UNSUCCESSFUL = "PREVIOUS_VERIFICATION_UNSUCCESSFUL"
RULE_LARGE_SIZE_CHANGE = "LARGE_SIZE_CHANGE"
RULE_OBJECT_COUNT_DECREASED = "OBJECT_COUNT_DECREASED"
RULE_SCHEMA_CHANGED = "SCHEMA_CHANGED"
RULE_APPLICATION_RECENT_FAILURE = "APPLICATION_RECENT_FAILURE"
RULE_DETERMINISTIC_FINDING = "DETERMINISTIC_PRETEST_FINDING"
RULES = (
    RULE_WARNINGS,
    RULE_PREVIOUS_UNSUCCESSFUL,
    RULE_LARGE_SIZE_CHANGE,
    RULE_OBJECT_COUNT_DECREASED,
    RULE_SCHEMA_CHANGED,
    RULE_APPLICATION_RECENT_FAILURE,
    RULE_DETERMINISTIC_FINDING,
)
LARGE_SIZE_CHANGE_PCT = 50.0


def rule_findings(
    *,
    warning_count: int | float | None,
    previous_verification_unsuccessful: bool | None,
    size_change_pct: float | None,
    object_count_decreased: bool | None,
    schema_version_changed: bool | None,
    application_recent_failure: bool | None,
    deterministic_finding: bool | None,
) -> tuple[str, ...]:
    """Cheap, documented pre-test health rules. No model involved.

    A rule that cannot be evaluated (None input) simply does not fire. A
    deterministic finding proves a package is broken without restoring it;
    when it fires, the credit belongs to the rule, not to any model.
    """
    fired: list[str] = []
    if warning_count is not None and float(warning_count) > 0:
        fired.append(RULE_WARNINGS)
    if previous_verification_unsuccessful:
        fired.append(RULE_PREVIOUS_UNSUCCESSFUL)
    if size_change_pct is not None and math.isfinite(float(size_change_pct)):
        if abs(float(size_change_pct)) >= LARGE_SIZE_CHANGE_PCT:
            fired.append(RULE_LARGE_SIZE_CHANGE)
    if object_count_decreased:
        fired.append(RULE_OBJECT_COUNT_DECREASED)
    if schema_version_changed:
        fired.append(RULE_SCHEMA_CHANGED)
    if application_recent_failure:
        fired.append(RULE_APPLICATION_RECENT_FAILURE)
    if deterministic_finding:
        fired.append(RULE_DETERMINISTIC_FINDING)
    return tuple(fired)


def rule_score(findings: tuple[str, ...] | list[str]) -> float:
    """Share of the documented rules that fired, in [0, 1].

    A deterministic finding counts double: it is proof, not a heuristic.
    """
    weight = sum(2.0 if name == RULE_DETERMINISTIC_FINDING else 1.0 for name in findings)
    return round(clamp01(weight / (len(RULES) + 1)), 6)


__all__ = [
    "CRITICALITY_WEIGHTS",
    "MIN_COST_SECONDS",
    "RULES",
    "ScoringError",
    "Urgency",
    "UtilityBreakdown",
    "Weights",
    "compute_utility",
    "dependency_indicator",
    "effective_uncertainty",
    "normalise_criticality",
    "rule_findings",
    "rule_score",
    "verification_urgency",
]
