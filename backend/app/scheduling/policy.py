"""Verification policies: validation, defaults, overrides and storage.

A verification policy is independent of the backup policy. It says which
applications are in scope, which strategy ranks candidates, how large the
verification budget is, how often a plan is generated, and whether a
generated plan waits for a person (MANUAL_APPROVAL, the default) or runs
by itself (AUTOMATIC, which additionally needs a deployment-wide switch).

The default weights below are development defaults chosen to make every
term visible in a plan. They are not empirically optimal, and Phase 7 is
where validation data may justify different values.
"""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import asdict, dataclass, field, replace
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import Application, VerificationPolicy
from app.models.enums import (
    EXECUTION_MANUAL_APPROVAL,
    EXECUTION_MODES,
    FALLBACK_STRATEGIES,
    SCHEDULING_STRATEGIES,
    SELECTION_GREEDY,
    SELECTION_METHODS,
    STRATEGY_RULE_BASED,
    STRATEGY_UNCERTAINTY_AWARE,
    VERIFICATION_POLICY_ID_PREFIX,
)
from app.scheduling.scoring import Weights

SCHEDULER_VERSION = "6.0"

# Bounds. Absolute ceilings on budget, tests and candidates also come from
# settings so a deployment can tighten them.
MIN_INTERVAL_MINUTES = 15
MAX_INTERVAL_MINUTES = 10_080
MIN_BUDGET_SECONDS = 60
MAX_WEIGHT = 10.0
MAX_PREDICTION_AGE_MINUTES = 10_080
MAX_RETEST_HOURS = 8_760
MIN_COST_FLOOR_SECONDS = 1
MAX_COST_FLOOR_SECONDS = 7_200


class PolicyError(ValueError):
    """Raised for an invalid policy or plan configuration."""


class PolicyNotFoundError(PolicyError):
    pass


class PolicyConflictError(PolicyError):
    pass


@dataclass
class EffectivePolicy:
    """The fully resolved configuration a plan is generated under.

    Built from a stored policy, from defaults, or from either plus explicit
    overrides. Frozen into the plan as its configuration snapshot.
    """

    policy_id: str | None = None
    name: str = "development-defaults"
    application_scope: list[str] | None = None
    scheduling_strategy: str = STRATEGY_UNCERTAINTY_AWARE
    fallback_strategy: str = STRATEGY_RULE_BASED
    selection_method: str = SELECTION_GREEDY
    execution_mode: str = EXECUTION_MANUAL_APPROVAL
    schedule_interval_minutes: int = 1440
    verification_budget_seconds: int = 3600
    maximum_tests_per_plan: int = 5
    maximum_candidate_count: int = 100
    minimum_estimated_test_cost_seconds: int = 60
    prediction_max_age_minutes: int = 1440
    verified_backup_retest_interval_hours: int = 720
    failed_backup_retest_interval_hours: int = 24
    inconclusive_retest_interval_hours: int = 6
    maximum_deferral_hours: int = 168
    include_research_backups: bool = False
    risk_weight: float = 1.0
    uncertainty_weight: float = 0.5
    dependency_weight: float = 0.25
    urgency_weight: float = 0.25
    random_seed: int = 42
    notes: list[str] = field(default_factory=list)

    @property
    def weights(self) -> Weights:
        return Weights(
            risk=self.risk_weight,
            uncertainty=self.uncertainty_weight,
            dependency=self.dependency_weight,
            urgency=self.urgency_weight,
        )

    def snapshot(self) -> dict[str, Any]:
        document = asdict(self)
        document["weights"] = self.weights.as_dict()
        document["scheduler_version"] = SCHEDULER_VERSION
        return document

    def version(self) -> str:
        """Short digest of the configuration, so plans can be grouped by it."""
        payload = asdict(self)
        payload.pop("notes", None)
        encoded = json.dumps(payload, sort_keys=True, default=str).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()[:16]


# Fields an operator may set on a policy, and on a plan request as overrides.
POLICY_FIELDS = (
    "application_scope",
    "scheduling_strategy",
    "fallback_strategy",
    "selection_method",
    "execution_mode",
    "schedule_interval_minutes",
    "verification_budget_seconds",
    "maximum_tests_per_plan",
    "maximum_candidate_count",
    "minimum_estimated_test_cost_seconds",
    "prediction_max_age_minutes",
    "verified_backup_retest_interval_hours",
    "failed_backup_retest_interval_hours",
    "inconclusive_retest_interval_hours",
    "maximum_deferral_hours",
    "include_research_backups",
    "risk_weight",
    "uncertainty_weight",
    "dependency_weight",
    "urgency_weight",
    "random_seed",
)
PLAN_OVERRIDE_FIELDS = (
    "application_scope",
    "scheduling_strategy",
    "fallback_strategy",
    "selection_method",
    "verification_budget_seconds",
    "maximum_tests_per_plan",
    "maximum_candidate_count",
    "risk_weight",
    "uncertainty_weight",
    "dependency_weight",
    "urgency_weight",
    "random_seed",
)


def _int_in(name: str, value: Any, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise PolicyError(f"{name} must be an integer")
    if value < low or value > high:
        raise PolicyError(f"{name} must be between {low} and {high}, got {value}")
    return value


def _weight(name: str, value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise PolicyError(f"{name} must be a number")
    number = float(value)
    if not math.isfinite(number):
        raise PolicyError(f"{name} must be finite")
    if number < 0 or number > MAX_WEIGHT:
        raise PolicyError(f"{name} must be between 0 and {MAX_WEIGHT}, got {number}")
    return number


def validate(policy: EffectivePolicy) -> EffectivePolicy:
    """Refuse any configuration that could run unbounded or score nonsense."""
    settings = get_settings()
    if policy.scheduling_strategy not in SCHEDULING_STRATEGIES:
        raise PolicyError(
            f"scheduling_strategy must be one of {list(SCHEDULING_STRATEGIES)}"
        )
    if policy.fallback_strategy not in FALLBACK_STRATEGIES:
        raise PolicyError(
            f"fallback_strategy must be one of {list(FALLBACK_STRATEGIES)}; a model-based "
            "strategy cannot be the fallback for a missing model"
        )
    if policy.selection_method not in SELECTION_METHODS:
        raise PolicyError(f"selection_method must be one of {list(SELECTION_METHODS)}")
    if policy.execution_mode not in EXECUTION_MODES:
        raise PolicyError(f"execution_mode must be one of {list(EXECUTION_MODES)}")

    _int_in("schedule_interval_minutes", policy.schedule_interval_minutes,
            MIN_INTERVAL_MINUTES, MAX_INTERVAL_MINUTES)
    _int_in("verification_budget_seconds", policy.verification_budget_seconds,
            MIN_BUDGET_SECONDS, settings.scheduling_max_budget_seconds)
    _int_in("maximum_tests_per_plan", policy.maximum_tests_per_plan,
            1, settings.scheduling_max_tests_per_plan)
    _int_in("maximum_candidate_count", policy.maximum_candidate_count,
            1, settings.scheduling_max_candidates)
    _int_in("minimum_estimated_test_cost_seconds", policy.minimum_estimated_test_cost_seconds,
            MIN_COST_FLOOR_SECONDS, MAX_COST_FLOOR_SECONDS)
    _int_in("prediction_max_age_minutes", policy.prediction_max_age_minutes,
            1, MAX_PREDICTION_AGE_MINUTES)
    for name in (
        "verified_backup_retest_interval_hours",
        "failed_backup_retest_interval_hours",
        "inconclusive_retest_interval_hours",
        "maximum_deferral_hours",
    ):
        _int_in(name, getattr(policy, name), 1, MAX_RETEST_HOURS)
    _int_in("random_seed", policy.random_seed, 0, 2**31 - 1)
    if policy.minimum_estimated_test_cost_seconds > policy.verification_budget_seconds:
        raise PolicyError(
            "minimum_estimated_test_cost_seconds exceeds the verification budget, so no "
            "test could ever fit"
        )
    for name in ("risk_weight", "uncertainty_weight", "dependency_weight", "urgency_weight"):
        setattr(policy, name, _weight(name, getattr(policy, name)))
    if policy.scheduling_strategy == STRATEGY_UNCERTAINTY_AWARE and policy.weights.total() <= 0:
        raise PolicyError("at least one scheduling weight must be positive")
    if not isinstance(policy.include_research_backups, bool):
        raise PolicyError("include_research_backups must be a boolean")
    if policy.include_research_backups and not settings.research_mode_enabled:
        raise PolicyError(
            "include_research_backups requires RESEARCH_MODE_ENABLED; normal plans never "
            "include disposable research workloads"
        )
    if policy.application_scope is not None:
        if not isinstance(policy.application_scope, list) or not all(
            isinstance(item, str) and 0 < len(item) <= 64 for item in policy.application_scope
        ):
            raise PolicyError("application_scope must be a list of application ids")
        if not policy.application_scope:
            raise PolicyError(
                "application_scope must not be empty; omit it to mean every application"
            )
        policy.application_scope = sorted(set(policy.application_scope))
    return policy


def validate_scope_exists(session: Session, scope: list[str] | None) -> None:
    if not scope:
        return
    known = set(session.execute(select(Application.application_id)).scalars())
    unknown = [item for item in scope if item not in known]
    if unknown:
        raise PolicyError(f"application_scope names unregistered application(s) {unknown}")


# ---------------------------------------------------------------------------
# Conversions
# ---------------------------------------------------------------------------


def _scope_from_text(value: str | None) -> list[str] | None:
    if not value:
        return None
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError):
        return None
    return parsed if isinstance(parsed, list) else None


def from_record(record: VerificationPolicy) -> EffectivePolicy:
    values = {name: getattr(record, name) for name in POLICY_FIELDS if name != "application_scope"}
    return EffectivePolicy(
        policy_id=record.policy_id,
        name=record.name,
        application_scope=_scope_from_text(record.application_scope),
        **values,
    )


def with_overrides(base: EffectivePolicy, overrides: dict[str, Any] | None) -> EffectivePolicy:
    """Apply plan-request overrides. Unknown keys are refused, not ignored."""
    if not overrides:
        return validate(replace(base, notes=list(base.notes)))
    unknown = set(overrides) - set(PLAN_OVERRIDE_FIELDS)
    if unknown:
        raise PolicyError(f"cannot override {sorted(unknown)} on a plan request")
    applied = {key: value for key, value in overrides.items() if value is not None}
    notes = list(base.notes)
    if applied:
        notes.append(f"plan overrides applied: {sorted(applied)}")
    return validate(replace(base, notes=notes, **applied))


def defaults() -> EffectivePolicy:
    return EffectivePolicy(notes=["documented development defaults; not empirically tuned"])


# ---------------------------------------------------------------------------
# Storage
# ---------------------------------------------------------------------------


def _next_policy_id(session: Session) -> str:
    count = session.execute(select(func.count()).select_from(VerificationPolicy)).scalar_one()
    return f"{VERIFICATION_POLICY_ID_PREFIX}{count + 1:04d}"


def list_policies(session: Session) -> list[VerificationPolicy]:
    return list(
        session.execute(
            select(VerificationPolicy).order_by(VerificationPolicy.created_at,
                                                VerificationPolicy.policy_id)
        ).scalars()
    )


def get_policy(session: Session, policy_id: str) -> VerificationPolicy:
    record = session.get(VerificationPolicy, policy_id)
    if record is None:
        raise PolicyNotFoundError(f"verification policy {policy_id} was not found")
    return record


def _apply(record: VerificationPolicy, policy: EffectivePolicy) -> None:
    for name in POLICY_FIELDS:
        if name == "application_scope":
            record.application_scope = (
                json.dumps(policy.application_scope) if policy.application_scope else None
            )
        else:
            setattr(record, name, getattr(policy, name))


def create_policy(
    session: Session,
    *,
    name: str,
    description: str | None = None,
    enabled: bool = False,
    values: dict[str, Any] | None = None,
) -> VerificationPolicy:
    if not name or len(name) > 120:
        raise PolicyError("name must be 1-120 characters")
    unknown = set(values or {}) - set(POLICY_FIELDS)
    if unknown:
        raise PolicyError(f"unknown policy field(s) {sorted(unknown)}")
    policy = validate(
        replace(defaults(), name=name, **{k: v for k, v in (values or {}).items() if v is not None})
    )
    validate_scope_exists(session, policy.application_scope)
    for attempt in range(5):
        record = VerificationPolicy(
            policy_id=_next_policy_id(session),
            name=name,
            description=description,
            enabled=bool(enabled),
        )
        _apply(record, policy)
        session.add(record)
        try:
            session.commit()
        except IntegrityError as exc:
            session.rollback()
            if session.execute(
                select(VerificationPolicy).where(VerificationPolicy.name == name)
            ).scalar_one_or_none():
                raise PolicyConflictError(f"a verification policy named {name!r} exists") from exc
            if attempt == 4:
                raise PolicyError("could not allocate a policy id") from exc
            continue
        session.refresh(record)
        return record
    raise PolicyError("could not allocate a policy id")  # pragma: no cover


def update_policy(
    session: Session,
    record: VerificationPolicy,
    *,
    changes: dict[str, Any],
) -> VerificationPolicy:
    """Validate the merged result before writing anything.

    Editing a policy never touches plans already generated from it: each
    plan carries its own frozen configuration snapshot.
    """
    meta = {"name", "description", "enabled"}
    unknown = set(changes) - set(POLICY_FIELDS) - meta
    if unknown:
        raise PolicyError(f"unknown policy field(s) {sorted(unknown)}")
    merged = from_record(record)
    field_changes = {k: v for k, v in changes.items() if k in POLICY_FIELDS}
    if "application_scope" in changes and changes["application_scope"] is None:
        merged.application_scope = None
        field_changes.pop("application_scope", None)
    merged = validate(replace(merged, **{k: v for k, v in field_changes.items() if v is not None}))
    validate_scope_exists(session, merged.application_scope)
    if "name" in changes and changes["name"]:
        if len(changes["name"]) > 120:
            raise PolicyError("name must be 1-120 characters")
        record.name = changes["name"]
    if "description" in changes:
        record.description = changes["description"]
    if "enabled" in changes and changes["enabled"] is not None:
        record.enabled = bool(changes["enabled"])
    _apply(record, merged)
    try:
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise PolicyConflictError("a verification policy with that name exists") from exc
    session.refresh(record)
    return record


def policy_to_dict(record: VerificationPolicy) -> dict[str, Any]:
    settings = get_settings()
    resolved = from_record(record)
    return {
        "policy_id": record.policy_id,
        "name": record.name,
        "description": record.description,
        "enabled": record.enabled,
        **{name: getattr(resolved, name) for name in POLICY_FIELDS},
        "weights_normalised": resolved.weights.normalised(),
        "automatic_execution_effective": (
            record.execution_mode == "AUTOMATIC"
            and settings.scheduling_automatic_execution_allowed
        ),
        "last_scheduled_at": record.last_scheduled_at.isoformat()
        if record.last_scheduled_at
        else None,
        "created_at": record.created_at.isoformat() if record.created_at else None,
        "updated_at": record.updated_at.isoformat() if record.updated_at else None,
    }


__all__ = [
    "EffectivePolicy",
    "PLAN_OVERRIDE_FIELDS",
    "POLICY_FIELDS",
    "PolicyConflictError",
    "PolicyError",
    "PolicyNotFoundError",
    "SCHEDULER_VERSION",
    "create_policy",
    "defaults",
    "from_record",
    "get_policy",
    "list_policies",
    "policy_to_dict",
    "update_policy",
    "validate",
    "validate_scope_exists",
    "with_overrides",
]
