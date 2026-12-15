"""Offline scheduling evaluation harness, for Phase 7 experiments.

Replays held-out Phase 4 rows through every strategy under equal budgets
and measures what each would have found. Nothing here runs a restore, and
no result is produced without a real dataset and a research-trained model
(fixture inputs are accepted only by tests, and are labelled as such).

Leakage boundary
----------------
Each row is split into two objects:

* a :class:`SchedulingCandidate`: features, prediction, *estimated* cost.
  This is all a strategy ever sees;
* a hidden :class:`ReplayOutcome`: the ground-truth label and the
  *observed* verification duration. Only the metric code reads it, after
  selection.

Estimated costs come from the training split's observed durations (its
median), never from the held-out row's own duration. Budgets are
fractions of the pool's total *estimated* cost, so the budget itself
carries no outcome information.

Fairness
--------
Every strategy receives the same candidate pool, the same estimated costs,
the same budget, the same test limit and the same overdue rule. RANDOM is
repeated over several seeds. Weights for the proposed method should be
chosen with :func:`tune_weights` on the validation split; the test split
is for the final comparison only.
"""
from __future__ import annotations

import csv
import itertools
import json
import math
import random
import re
import statistics
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Sequence

from app.config import get_settings
from app.ml.dataset import LoadedDataset
from app.models.enums import (
    MODEL_ORIGIN_RESEARCH,
    SPLIT_HOLDOUT,
    SPLIT_TEST,
    SPLIT_TRAIN,
    SPLIT_VALIDATION,
    STRATEGY_NEWEST_FIRST,
    STRATEGY_PERIODIC,
    STRATEGY_RANDOM,
    STRATEGY_RISK_ONLY,
    STRATEGY_RULE_BASED,
    STRATEGY_UNCERTAINTY_AWARE,
)
from app.research.schema import FEATURE_SCHEMA_VERSION
from app.scheduling.algorithms import SchedulingCandidate, run_strategy
from app.scheduling.cost_estimation import estimate_for_replay
from app.scheduling.scoring import (
    UNFAMILIAR_INPUT_FLAGS,
    Weights,
    dependency_indicator,
    normalise_criticality,
    rule_findings,
    verification_urgency,
)

OBSERVED_COST_COLUMN = "total_verification_duration_seconds"
EVALUATION_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")

# Ablation variants. Each is a utility strategy with a fixed weight shape.
ABLATION_RISK_UNCERTAINTY = "ABLATION_RISK_UNCERTAINTY"
ABLATION_RISK_UNCERTAINTY_CONTEXT = "ABLATION_RISK_UNCERTAINTY_CONTEXT"
BASELINES = (
    STRATEGY_RANDOM,
    STRATEGY_NEWEST_FIRST,
    STRATEGY_PERIODIC,
    STRATEGY_RULE_BASED,
    STRATEGY_RISK_ONLY,
    STRATEGY_UNCERTAINTY_AWARE,
)
ABLATIONS = (
    STRATEGY_RISK_ONLY,
    ABLATION_RISK_UNCERTAINTY,
    ABLATION_RISK_UNCERTAINTY_CONTEXT,
    STRATEGY_UNCERTAINTY_AWARE,
)
DEFAULT_BUDGET_FRACTIONS = (0.1, 0.2, 0.3, 0.5)
DEFAULT_DEFERRAL_HOURS = 168.0

# Which candidate information replay may use. ONLINE_PARITY (the default)
# withholds what the live planner cannot see, because it does not read
# manifests: metadata-mismatch counts and deterministic pre-test findings.
# EXTENDED_OFFLINE adds them, and its results describe an idealised planner,
# not operational behaviour.
FEATURES_ONLINE_PARITY = "ONLINE_PARITY"
FEATURES_EXTENDED_OFFLINE = "EXTENDED_OFFLINE"

STRATEGY_LABELS = {
    STRATEGY_PERIODIC: "PERIODIC (offline oldest-first proxy)",
}
REPLAY_DIFFERENCES = [
    "PERIODIC: each research backup was verified once, at snapshot time, so the "
    "export carries no per-backup verification history; replay orders by backup "
    "age and is an oldest-first proxy, not an authentic periodic policy.",
    "RULE_BASED: the 'previous verification unsuccessful' rule cannot fire in "
    "replay, and 'application recent failure' uses the application's earlier "
    "failure rate rather than its latest verdict.",
    "Unscored candidates are treated as maximally uncertain. That is an "
    "exploration heuristic, not a model-estimated uncertainty.",
    "Every strategy applies the same overdue-untested rule when a maximum "
    "deferral is configured, and none when it is not.",
]


class EvaluationError(RuntimeError):
    """Raised when an evaluation cannot be performed defensibly."""


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


# ---------------------------------------------------------------------------
# Inputs
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ReplayOutcome:
    """Ground truth, visible only to metric computation."""

    label: int
    observed_cost_seconds: float
    criticality: float
    group: str


@dataclass(frozen=True)
class Prediction:
    failure_probability: float
    uncertainty_score: float | None
    input_quality_flags: tuple[str, ...] = ()


@dataclass
class EvaluationConfig:
    split: str = SPLIT_TEST
    budget_fractions: tuple[float, ...] = DEFAULT_BUDGET_FRACTIONS
    strategies: tuple[str, ...] = BASELINES + (
        ABLATION_RISK_UNCERTAINTY,
        ABLATION_RISK_UNCERTAINTY_CONTEXT,
    )
    weights: Weights = field(default_factory=lambda: Weights(1.0, 0.5, 0.25, 0.25))
    seed: int = 42
    random_repeats: int = 20
    resampling: str = "NONE"  # or GROUP_BOOTSTRAP
    bootstrap_replicates: int = 200
    min_groups_for_intervals: int = 10
    maximum_tests: int | None = None
    maximum_deferral_hours: float | None = None
    selection_method: str = "GREEDY"
    feature_availability: str = FEATURES_ONLINE_PARITY

    def validate(self) -> "EvaluationConfig":
        if self.feature_availability not in (FEATURES_ONLINE_PARITY, FEATURES_EXTENDED_OFFLINE):
            raise EvaluationError("feature_availability must be ONLINE_PARITY or EXTENDED_OFFLINE")
        if self.split == SPLIT_TRAIN:
            raise EvaluationError("the training split cannot be used for evaluation")
        if self.split not in (SPLIT_VALIDATION, SPLIT_TEST, SPLIT_HOLDOUT):
            raise EvaluationError(f"unknown split {self.split!r}")
        if not self.budget_fractions:
            raise EvaluationError("at least one budget fraction is required")
        for fraction in self.budget_fractions:
            if not (isinstance(fraction, (int, float)) and 0 < fraction <= 1):
                raise EvaluationError("budget fractions must be in (0, 1]")
        if self.resampling not in ("NONE", "GROUP_BOOTSTRAP"):
            raise EvaluationError("resampling must be NONE or GROUP_BOOTSTRAP")
        if not 1 <= self.random_repeats <= 1000:
            raise EvaluationError("random_repeats must be between 1 and 1000")
        if not 1 <= self.bootstrap_replicates <= 2000:
            raise EvaluationError("bootstrap_replicates must be between 1 and 2000")
        known = set(BASELINES) | {ABLATION_RISK_UNCERTAINTY, ABLATION_RISK_UNCERTAINTY_CONTEXT}
        unknown = set(self.strategies) - known
        if unknown:
            raise EvaluationError(f"unknown strategies {sorted(unknown)}")
        self.weights.validate()
        return self

    def as_dict(self) -> dict[str, Any]:
        return {
            "split": self.split,
            "budget_fractions": list(self.budget_fractions),
            "strategies": list(self.strategies),
            "weights": self.weights.as_dict(),
            "seed": self.seed,
            "random_repeats": self.random_repeats,
            "resampling": self.resampling,
            "bootstrap_replicates": self.bootstrap_replicates,
            "min_groups_for_intervals": self.min_groups_for_intervals,
            "maximum_tests": self.maximum_tests,
            "maximum_deferral_hours": self.maximum_deferral_hours,
            "selection_method": self.selection_method,
            "feature_availability": self.feature_availability,
        }


def _strategy_spec(name: str, weights: Weights) -> tuple[str, Weights]:
    """Map an evaluation variant to (algorithm strategy, weights)."""
    if name == ABLATION_RISK_UNCERTAINTY:
        return STRATEGY_UNCERTAINTY_AWARE, Weights(
            weights.risk, weights.uncertainty, 0.0, 0.0, use_criticality=False
        )
    if name == ABLATION_RISK_UNCERTAINTY_CONTEXT:
        return STRATEGY_UNCERTAINTY_AWARE, Weights(
            weights.risk, weights.uncertainty, weights.dependency, 0.0, use_criticality=True
        )
    return name, weights


# ---------------------------------------------------------------------------
# Building the replay
# ---------------------------------------------------------------------------


def read_observed_costs(directory: Path) -> dict[str, float | None]:
    path = Path(directory) / "outcomes.csv"
    if not path.is_file():
        raise EvaluationError(f"no outcomes.csv in {directory}")
    costs: dict[str, float | None] = {}
    with path.open(encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        if OBSERVED_COST_COLUMN not in (reader.fieldnames or []):
            raise EvaluationError(
                f"outcomes.csv has no {OBSERVED_COST_COLUMN} column, so observed "
                "verification costs are unavailable"
            )
        for row in reader:
            raw = (row.get(OBSERVED_COST_COLUMN) or "").strip()
            try:
                value = float(raw) if raw else None
            except ValueError:
                value = None
            if value is not None and (not math.isfinite(value) or value <= 0):
                value = None
            costs[row["sample_id"]] = value
    return costs


@dataclass
class Replay:
    candidates: list[SchedulingCandidate]
    outcomes: dict[str, ReplayOutcome]
    excluded: dict[str, str]
    cost_method: str
    warnings: list[str] = field(default_factory=list)


def _bool(value: Any) -> bool | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    lowered = str(value).strip().lower()
    if lowered in ("true", "1"):
        return True
    if lowered in ("false", "0"):
        return False
    return None


def _num(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def build_replay(
    dataset: LoadedDataset,
    predictions: dict[str, Prediction],
    observed_costs: dict[str, float | None],
    *,
    split: str,
    maximum_deferral_hours: float | None,
    feature_availability: str = FEATURES_ONLINE_PARITY,
) -> Replay:
    """Turn dataset rows into label-free candidates plus hidden outcomes."""
    extended = feature_availability == FEATURES_EXTENDED_OFFLINE
    ids = dataset.split_ids(split)
    if not ids:
        raise EvaluationError(f"the dataset has no {split} split")
    train_costs = [
        observed_costs[s] for s in dataset.split_ids(SPLIT_TRAIN)
        if observed_costs.get(s) is not None
    ]
    cost = estimate_for_replay(train_costs, minimum_seconds=1.0)
    warnings: list[str] = []
    if cost.estimation_method != "TRAINING_SPLIT_MEDIAN":
        warnings.append(
            "too few observed training-split durations; estimated costs use the "
            "documented development default"
        )

    deferral = float(maximum_deferral_hours or DEFAULT_DEFERRAL_HOURS)
    candidates: list[SchedulingCandidate] = []
    outcomes: dict[str, ReplayOutcome] = {}
    excluded: dict[str, str] = {}
    for sample_id in ids:
        features = dataset.features.get(sample_id, {})
        observed = observed_costs.get(sample_id)
        if observed is None:
            excluded[sample_id] = "NO_OBSERVED_COST"
            continue
        label = dataset.labels.get(sample_id)
        if label not in (0, 1):
            excluded[sample_id] = "NO_LABEL"
            continue
        prediction = predictions.get(sample_id)
        criticality, _known = normalise_criticality(features.get("application_criticality"))
        dependency, _detail = dependency_indicator(
            schema_version_changed=_bool(features.get("schema_version_changed")),
            protected_services=_num(features.get("number_of_protected_services")),
            metadata_mismatch_count=(
                _num(features.get("dependency_metadata_mismatch_count")) if extended else None
            ),
        )
        age = _num(features.get("backup_age_hours"))
        app_hours = _num(features.get("hours_since_last_verification"))
        urgency = verification_urgency(
            staleness_hours=age,
            reference_hours=deferral,
            application_hours_since_verdict=app_hours,
            maximum_deferral_hours=deferral,
            never_proven=True,
        )
        size_change = _num(features.get("size_change_pct"))
        count_change = _num(features.get("file_count_change_pct"))
        failure_rate = _num(features.get("previous_verification_failure_rate"))
        rules = dataset.rules.get(sample_id, {})
        findings = rule_findings(
            warning_count=_num(features.get("warning_count")),
            previous_verification_unsuccessful=None,
            size_change_pct=size_change,
            object_count_decreased=(count_change < 0) if count_change is not None else None,
            schema_version_changed=_bool(features.get("schema_version_changed")),
            application_recent_failure=(failure_rate > 0) if failure_rate is not None else None,
            deterministic_finding=(
                bool(rules.get("rule_any_finding")) if (rules and extended) else None
            ),
        )
        available = prediction is not None and prediction.failure_probability is not None
        candidates.append(
            SchedulingCandidate(
                candidate_id=sample_id,
                application_id=None,
                estimated_cost_seconds=cost.estimated_duration_seconds,
                age_hours=age,
                staleness_hours=age,
                never_verified=True,
                failure_probability=prediction.failure_probability if available else None,
                uncertainty_score=prediction.uncertainty_score if available else None,
                prediction_available=available,
                unfamiliar_input=bool(
                    available and set(prediction.input_quality_flags) & UNFAMILIAR_INPUT_FLAGS
                ),
                criticality=criticality,
                dependency_indicator=dependency,
                urgency=urgency.urgency,
                overdue=urgency.overdue if maximum_deferral_hours else False,
                rule_findings=findings,
            )
        )
        outcomes[sample_id] = ReplayOutcome(
            label=int(label),
            observed_cost_seconds=float(observed),
            criticality=criticality,
            group=dataset.groups.get(sample_id, f"ungrouped:{sample_id}"),
        )
    if not candidates:
        raise EvaluationError("no row in the split has both a label and an observed cost")
    if len(excluded) > len(ids) / 2:
        raise EvaluationError(
            f"{len(excluded)} of {len(ids)} rows lack an observed cost or label; the "
            "evaluation would not represent the split"
        )
    return Replay(candidates, outcomes, excluded, cost.estimation_method, warnings)


# ---------------------------------------------------------------------------
# Scoring held-out rows with a registered model
# ---------------------------------------------------------------------------


def score_with_model(dataset: LoadedDataset, model_record: Any, sample_ids: Sequence[str]) -> dict[str, Prediction]:
    """Predict held-out rows with a registered model's artifact.

    Uses the same bundle, frame builder and input-quality flags as live
    inference. Reads features only; labels are never passed in.
    """
    from app.ml import registry
    from app.ml.inference import input_quality_flags
    from app.ml.preprocessing import build_frame

    bundle = registry.load_bundle(model_record)
    rows = [dataset.features[s] for s in sample_ids]
    if not rows:
        return {}
    frame = build_frame(rows, bundle.feature_columns)
    probabilities = bundle.estimator.predict_proba(frame)[:, 1]
    uncertainties: list[float | None] = [None] * len(rows)
    if bundle.ensemble is not None:
        estimates = bundle.ensemble.predict(frame)
        uncertainties = [estimate.uncertainty_score for estimate in estimates]
    result: dict[str, Prediction] = {}
    for index, sample_id in enumerate(sample_ids):
        flags = input_quality_flags(rows[index], bundle.feature_columns, bundle.distribution)
        result[sample_id] = Prediction(
            failure_probability=float(probabilities[index]),
            uncertainty_score=uncertainties[index],
            input_quality_flags=tuple(flags),
        )
    return result


# ---------------------------------------------------------------------------
# Metrics
# ---------------------------------------------------------------------------


def _ratio(numerator: float, denominator: float) -> float | None:
    return round(numerator / denominator, 6) if denominator else None


def selection_metrics(
    selected_ids: Sequence[str],
    pool_ids: Sequence[str],
    outcomes: dict[str, ReplayOutcome],
    budget_seconds: float,
) -> dict[str, Any]:
    """What a selection would have found, measured against hidden truth."""
    selected = set(selected_ids)
    failures = [s for s in pool_ids if outcomes[s].label == 1]
    found = [s for s in selected_ids if outcomes[s].label == 1]
    healthy = [s for s in selected_ids if outcomes[s].label == 0]
    actual = sum(outcomes[s].observed_cost_seconds for s in selected_ids)
    weighted_total = sum(outcomes[s].criticality for s in failures)
    weighted_found = sum(outcomes[s].criticality for s in found)
    return {
        "pool_size": len(pool_ids),
        "pool_failures": len(failures),
        "selected_count": len(selected),
        "failures_found": len(found),
        "failures_missed": len(failures) - len(found),
        "healthy_verified": len(healthy),
        "recall": _ratio(len(found), len(failures)),
        "precision": _ratio(len(found), len(selected)),
        "actual_cost_seconds": round(actual, 3),
        "failures_per_hour": _ratio(len(found), actual / 3600.0) if actual > 0 else None,
        "budget_seconds": round(budget_seconds, 3),
        "budget_utilisation": _ratio(actual, budget_seconds),
        "overrun_seconds": round(max(0.0, actual - budget_seconds), 3),
        "overrun": actual > budget_seconds,
        "criticality_weighted_recall": _ratio(weighted_found, weighted_total),
    }


def simulate_dispatch(
    selected_ids: Sequence[str],
    estimated: dict[str, float],
    outcomes: dict[str, ReplayOutcome],
    budget_seconds: float,
) -> dict[str, Any]:
    """Replay the live execution rule over a planned selection.

    Mirrors ``execution._advance``: items run in selection order; before
    each, its *estimate* must fit the budget left after the *observed*
    costs already consumed, otherwise it is skipped. A started verification
    always runs to completion, so the total can overrun.
    """
    consumed = 0.0
    executed: list[str] = []
    skipped: list[str] = []
    for candidate_id in selected_ids:
        if estimated[candidate_id] > budget_seconds - consumed:
            skipped.append(candidate_id)
            continue
        executed.append(candidate_id)
        consumed += outcomes[candidate_id].observed_cost_seconds
    failures = [s for s in outcomes if outcomes[s].label == 1]
    found = [s for s in executed if outcomes[s].label == 1]
    return {
        "dispatch_executed_count": len(executed),
        "dispatch_skipped_count": len(skipped),
        "dispatch_failures_found": len(found),
        "dispatch_recall": _ratio(len(found), len(failures)),
        "dispatch_precision": _ratio(len(found), len(executed)),
        "dispatch_actual_cost_seconds": round(consumed, 3),
        "dispatch_failures_per_hour": (
            _ratio(len(found), consumed / 3600.0) if consumed > 0 else None
        ),
        "dispatch_budget_utilisation": _ratio(consumed, budget_seconds),
        "dispatch_overrun_seconds": round(max(0.0, consumed - budget_seconds), 3),
        "dispatch_overrun": consumed > budget_seconds,
    }


METRIC_KEYS = (
    "selected_count",
    "failures_found",
    "failures_missed",
    "healthy_verified",
    "recall",
    "precision",
    "actual_cost_seconds",
    "failures_per_hour",
    "budget_utilisation",
    "overrun_seconds",
    "criticality_weighted_recall",
    "dispatch_executed_count",
    "dispatch_skipped_count",
    "dispatch_failures_found",
    "dispatch_recall",
    "dispatch_precision",
    "dispatch_actual_cost_seconds",
    "dispatch_failures_per_hour",
    "dispatch_budget_utilisation",
    "dispatch_overrun_seconds",
)


def _aggregate(runs: list[dict[str, Any]], with_interval: bool) -> dict[str, Any]:
    summary: dict[str, Any] = {"runs": len(runs)}
    for key in METRIC_KEYS:
        values = [r[key] for r in runs if r.get(key) is not None]
        if not values:
            summary[key] = None
            continue
        entry: dict[str, Any] = {"mean": round(statistics.fmean(values), 6), "n": len(values)}
        if with_interval and len(values) >= 20:
            ordered = sorted(values)
            low = ordered[int(0.025 * (len(ordered) - 1))]
            high = ordered[int(math.ceil(0.975 * (len(ordered) - 1)))]
            entry["interval_95"] = [round(low, 6), round(high, 6)]
        summary[key] = entry
    summary["overrun_rate"] = _ratio(sum(1 for r in runs if r.get("overrun")), len(runs))
    summary["dispatch_overrun_rate"] = _ratio(
        sum(1 for r in runs if r.get("dispatch_overrun")), len(runs)
    )
    return summary


# ---------------------------------------------------------------------------
# Running the comparison
# ---------------------------------------------------------------------------


def _pools(replay: Replay, config: EvaluationConfig) -> tuple[list[list[str]], list[str]]:
    """Candidate pools: the whole split, or grouped bootstrap replicates."""
    notes: list[str] = []
    ids = [c.candidate_id for c in replay.candidates]
    if config.resampling == "NONE":
        return [ids], notes
    groups: dict[str, list[str]] = {}
    for sample_id in ids:
        groups.setdefault(replay.outcomes[sample_id].group, []).append(sample_id)
    if len(groups) < config.min_groups_for_intervals:
        notes.append(
            f"only {len(groups)} independent workload groups; at least "
            f"{config.min_groups_for_intervals} are needed for grouped resampling, so the "
            "whole split was used once and no interval is reported"
        )
        return [ids], notes
    rng = random.Random(config.seed)
    names = sorted(groups)
    pools = []
    for _ in range(config.bootstrap_replicates):
        drawn = [rng.choice(names) for _ in names]
        pools.append([f"{s}#{k}" for k, g in enumerate(drawn) for s in groups[g]])
    notes.append(
        f"{config.bootstrap_replicates} grouped bootstrap replicates over {len(groups)} "
        "workload groups"
    )
    return pools, notes


def _materialise(
    pool: list[str], replay: Replay
) -> tuple[list[SchedulingCandidate], dict[str, ReplayOutcome]]:
    """Expand pool ids (which may carry #k replicate suffixes) into records."""
    by_id = {c.candidate_id: c for c in replay.candidates}
    candidates: list[SchedulingCandidate] = []
    outcomes: dict[str, ReplayOutcome] = {}
    for pool_id in pool:
        base = pool_id.split("#", 1)[0]
        original = by_id[base]
        candidates.append(
            SchedulingCandidate(**{**original.__dict__, "candidate_id": pool_id})
        )
        outcomes[pool_id] = replay.outcomes[base]
    return candidates, outcomes


def compare(replay: Replay, config: EvaluationConfig) -> dict[str, Any]:
    """Run every configured strategy over the same pools and budgets."""
    config.validate()
    pools, notes = _pools(replay, config)
    with_interval = config.resampling == "GROUP_BOOTSTRAP" and len(pools) > 1
    results: dict[tuple[str, float], list[dict[str, Any]]] = {}
    for pool in pools:
        candidates, outcomes = _materialise(pool, replay)
        pool_ids = [c.candidate_id for c in candidates]
        total_estimate = sum(c.estimated_cost_seconds for c in candidates)
        max_tests = config.maximum_tests or len(candidates)
        for fraction in config.budget_fractions:
            budget = max(total_estimate * fraction, 1.0)
            for name in config.strategies:
                strategy, weights = _strategy_spec(name, config.weights)
                seeds = (
                    [config.seed + i for i in range(config.random_repeats)]
                    if strategy == STRATEGY_RANDOM
                    else [config.seed]
                )
                for seed in seeds:
                    selection = run_strategy(
                        strategy,
                        candidates,
                        budget_seconds=budget,
                        maximum_tests=max_tests,
                        weights=weights,
                        seed=seed,
                        selection_method=config.selection_method,
                        overdue_first=config.maximum_deferral_hours is not None,
                    )
                    metrics = selection_metrics(
                        selection.selected_ids, pool_ids, outcomes, budget
                    )
                    metrics.update(simulate_dispatch(
                        selection.selected_ids,
                        {c.candidate_id: c.estimated_cost_seconds for c in candidates},
                        outcomes,
                        budget,
                    ))
                    results.setdefault((name, fraction), []).append(metrics)
    rows = []
    for (name, fraction), runs in sorted(results.items(), key=lambda kv: (kv[0][1], kv[0][0])):
        rows.append(
            {"strategy": name, "strategy_label": STRATEGY_LABELS.get(name, name),
             "budget_fraction": fraction, **_aggregate(runs, with_interval)}
        )
    return {"results": rows, "pool_count": len(pools), "notes": notes}


def evaluate(
    dataset: LoadedDataset,
    predictions: dict[str, Prediction],
    config: EvaluationConfig,
    *,
    model_info: dict[str, Any] | None = None,
    allow_fixture: bool = False,
    evaluation_id: str | None = None,
) -> dict[str, Any]:
    """Validate inputs, replay, compare, and assemble a self-describing report."""
    config.validate()
    model_info = model_info or {}
    if dataset.feature_schema_version != FEATURE_SCHEMA_VERSION:
        raise EvaluationError(
            f"dataset feature schema {dataset.feature_schema_version} does not match "
            f"{FEATURE_SCHEMA_VERSION}"
        )
    if not dataset.is_research_data and not allow_fixture:
        raise EvaluationError(
            "the dataset is not research data; scheduling evaluations require a dataset "
            "built from executed backups and verifications"
        )
    origin = model_info.get("origin")
    if origin is not None and origin != MODEL_ORIGIN_RESEARCH and not allow_fixture:
        raise EvaluationError("the model is not research-trained and cannot be evaluated")
    if model_info.get("dataset_version") not in (None, dataset.dataset_version):
        raise EvaluationError(
            f"the model was trained on dataset {model_info.get('dataset_version')}, not "
            f"{dataset.dataset_version}; its held-out split would not be held out"
        )

    observed = read_observed_costs(dataset.directory)
    replay = build_replay(
        dataset, predictions, observed, split=config.split,
        maximum_deferral_hours=config.maximum_deferral_hours,
        feature_availability=config.feature_availability,
    )
    comparison = compare(replay, config)

    warnings = list(replay.warnings)
    if config.split == SPLIT_VALIDATION:
        warnings.append(
            "validation split: it selected and calibrated the model, so these results are "
            "optimistic and are for choosing weights, not for final claims"
        )
    failures = sum(1 for o in replay.outcomes.values() if o.label == 1)
    if failures == 0:
        warnings.append("the split contains no confirmed failure; recall is undefined")
    unscored = sum(1 for c in replay.candidates if not c.prediction_available)
    if unscored:
        warnings.append(f"{unscored} rows had no prediction and used the unscored policy")
    groups = {o.group for o in replay.outcomes.values()}

    research_evidence = (
        dataset.is_research_data
        and origin == MODEL_ORIGIN_RESEARCH
        and config.split in (SPLIT_TEST, SPLIT_HOLDOUT)
        and not allow_fixture
    )
    summary = [
        {
            "strategy": row["strategy"],
            "strategy_label": row["strategy_label"],
            "budget_fraction": row["budget_fraction"],
            "recall": (row.get("recall") or {}).get("mean"),
            "precision": (row.get("precision") or {}).get("mean"),
            "failures_per_hour": (row.get("failures_per_hour") or {}).get("mean"),
            "dispatch_recall": (row.get("dispatch_recall") or {}).get("mean"),
            "dispatch_overrun_rate": row.get("dispatch_overrun_rate"),
        }
        for row in comparison["results"]
    ]
    return {
        "evaluation_id": evaluation_id,
        "created_at": _utcnow().isoformat(),
        "dataset_version": dataset.dataset_version,
        "dataset_is_research_data": dataset.is_research_data,
        "split": config.split,
        "model": model_info,
        "configuration": config.as_dict(),
        "rows_evaluated": len(replay.candidates),
        "rows_excluded": replay.excluded,
        "confirmed_failures": failures,
        "workload_groups": len(groups),
        "estimated_cost_method": replay.cost_method,
        "results": comparison["results"],
        "summary": summary,
        "pool_count": comparison["pool_count"],
        "notes": comparison["notes"],
        "replay_differences_from_live_scheduling": REPLAY_DIFFERENCES + (
            ["EXTENDED_OFFLINE features (manifest mismatch counts, deterministic "
             "findings) are not visible to the live planner; these results describe "
             "an idealised planner."]
            if config.feature_availability == FEATURES_EXTENDED_OFFLINE else []
        ),
        "metric_notes": {
            "planned": "selected_count, recall, precision, actual_cost_seconds and overrun "
            "count every planned selection as executed.",
            "dispatch": "dispatch_* metrics replay the live rule: an item starts only if "
            "its estimate fits the budget left after observed costs; started items "
            "always finish.",
        },
        "warnings": warnings,
        "results_are_research_evidence": research_evidence,
        "evidence_note": (
            "Held-out research evaluation."
            if research_evidence
            else "NOT research evidence: fixture data, a non-research model, or a "
            "non-held-out split was used."
        ),
        "claims_note": (
            "Differences between strategies are reported as measured. No superiority "
            "claim is made here; read intervals and group counts before drawing one."
        ),
    }


# ---------------------------------------------------------------------------
# Weight tuning (validation split only)
# ---------------------------------------------------------------------------

DEFAULT_GRID = {
    "risk": (1.0,),
    "uncertainty": (0.0, 0.25, 0.5, 1.0),
    "dependency": (0.0, 0.25, 0.5),
    "urgency": (0.0, 0.25, 0.5),
}


def tune_weights(
    replay: Replay,
    *,
    split: str,
    budget_fractions: Sequence[float] = DEFAULT_BUDGET_FRACTIONS,
    grid: dict[str, Sequence[float]] | None = None,
) -> dict[str, Any]:
    """Grid-search the proposed method's weights on the validation split.

    Refuses any other split: tuning on the test split would make the final
    comparison meaningless. Ranks by mean recall across budgets, then by
    failures per hour. Nothing is written to any policy.
    """
    if split != SPLIT_VALIDATION:
        raise EvaluationError("weights may be tuned on the validation split only")
    grid = grid or DEFAULT_GRID
    ranked = []
    for risk, unc, dep, urg in itertools.product(
        grid["risk"], grid["uncertainty"], grid["dependency"], grid["urgency"]
    ):
        weights = Weights(risk, unc, dep, urg)
        if weights.total() <= 0:
            continue
        config = EvaluationConfig(
            split=split, budget_fractions=tuple(budget_fractions),
            strategies=(STRATEGY_UNCERTAINTY_AWARE,), weights=weights,
        )
        rows = compare(replay, config)["results"]
        recalls = [(r.get("recall") or {}).get("mean") for r in rows]
        rates = [(r.get("failures_per_hour") or {}).get("mean") for r in rows]
        mean_recall = statistics.fmean([v for v in recalls if v is not None]) if any(
            v is not None for v in recalls) else None
        mean_rate = statistics.fmean([v for v in rates if v is not None]) if any(
            v is not None for v in rates) else None
        ranked.append({"weights": weights.as_dict(), "mean_recall": mean_recall,
                       "mean_failures_per_hour": mean_rate})
    ranked.sort(key=lambda r: (-(r["mean_recall"] or -1), -(r["mean_failures_per_hour"] or -1)))
    return {
        "split": split,
        "candidates_evaluated": len(ranked),
        "ranking": ranked,
        "note": "Chosen on validation data only. Apply to a policy manually, then evaluate "
        "once on the test split.",
    }


# ---------------------------------------------------------------------------
# Persistence (CLI only)
# ---------------------------------------------------------------------------


def evaluation_dir(evaluation_id: str) -> Path:
    if not EVALUATION_ID_PATTERN.match(evaluation_id):
        raise EvaluationError(
            f"evaluation id {evaluation_id!r} must match {EVALUATION_ID_PATTERN.pattern}"
        )
    return Path(get_settings().research_data_dir) / "scheduling_evaluations" / evaluation_id


def write_report(report: dict[str, Any], evaluation_id: str) -> Path:
    directory = evaluation_dir(evaluation_id)
    if directory.exists() and any(directory.iterdir()):
        raise EvaluationError(f"evaluation {evaluation_id} already exists; choose a new id")
    directory.mkdir(parents=True, exist_ok=True)
    report = {**report, "evaluation_id": evaluation_id}
    (directory / "report.json").write_text(
        json.dumps(report, indent=2, sort_keys=True, default=str) + "\n", encoding="utf-8"
    )
    with (directory / "results.csv").open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["strategy", "budget_fraction", "runs", *[f"{k}_mean" for k in METRIC_KEYS],
                         "overrun_rate"])
        for row in report["results"]:
            writer.writerow(
                [row["strategy"], row["budget_fraction"], row["runs"],
                 *[(row.get(k) or {}).get("mean") if isinstance(row.get(k), dict) else None
                   for k in METRIC_KEYS],
                 row.get("overrun_rate")]
            )
    return directory


PredictionSource = Callable[[LoadedDataset, Sequence[str]], dict[str, Prediction]]

__all__ = [
    "ABLATIONS",
    "ABLATION_RISK_UNCERTAINTY",
    "ABLATION_RISK_UNCERTAINTY_CONTEXT",
    "BASELINES",
    "EvaluationConfig",
    "EvaluationError",
    "Prediction",
    "Replay",
    "ReplayOutcome",
    "build_replay",
    "compare",
    "evaluate",
    "read_observed_costs",
    "score_with_model",
    "selection_metrics",
    "tune_weights",
    "write_report",
]
