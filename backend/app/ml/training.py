"""The training pipeline.

The order of operations is the part that matters:

1. Load and validate the dataset, refusing anything that cannot support a
   defensible procedure.
2. Fit preprocessing on the **training split only**.
3. Fit the baselines and both classifiers.
4. Select a candidate on **validation** evidence against a documented
   policy.
5. Calibrate on validation.
6. Fit the uncertainty ensemble on training.
7. Only then, once nothing further will change, score the **held-out test
   split** exactly once.

The test split is read at step 7 and nowhere else. A test score that
influenced any earlier decision is not a held-out score, and a research
result built on one is worthless no matter how good it looks.
"""
from __future__ import annotations

import logging
import platform
import time
from dataclasses import dataclass, field
from typing import Any, Sequence

import numpy as np
import pandas as pd
import sklearn
from sklearn.dummy import DummyClassifier
from sklearn.ensemble import RandomForestClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import Pipeline

from app.ml import calibration as calibration_module
from app.ml import evaluation, explainability, uncertainty
from app.ml.config import TrainingConfig
from app.ml.dataset import LoadedDataset, validate_for_training
from app.ml.preprocessing import (
    FeatureLayout,
    assert_finite,
    build_frame,
    build_preprocessor,
    default_feature_columns,
    describe_training_data,
    feature_layout,
)
from app.models.enums import (
    MODEL_TYPE_LOGISTIC_REGRESSION,
    MODEL_TYPE_MAJORITY_BASELINE,
    MODEL_TYPE_RANDOM_FOREST,
    MODEL_TYPE_RULE_BASELINE,
    SPLIT_HOLDOUT,
    SPLIT_TEST,
    SPLIT_TRAIN,
    SPLIT_VALIDATION,
)
from app.research.schema import FEATURE_SCHEMA_VERSION

logger = logging.getLogger("control_plane.ml.training")


class TrainingError(RuntimeError):
    """Raised when training cannot proceed."""


@dataclass
class Candidate:
    """One trained candidate and how it did on validation."""

    name: str
    model_type: str
    pipeline: Any | None
    validation: evaluation.MetricSet
    training_seconds: float = 0.0
    selectable: bool = True
    notes: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "model_type": self.model_type,
            "selectable": self.selectable,
            "training_seconds": round(self.training_seconds, 4),
            "validation": self.validation.as_dict(),
            "notes": self.notes,
        }


@dataclass
class TrainingResult:
    """Everything the registry needs to persist, and the report needs to show."""

    config: TrainingConfig
    dataset: LoadedDataset
    feature_columns: list[str]
    layout: FeatureLayout
    selected_name: str
    selected_type: str
    selection_rationale: str
    pipeline: Any
    calibrated: Any
    calibration: calibration_module.CalibrationOutcome
    ensemble: uncertainty.UncertaintyEnsemble | None
    uncertainty_notes: dict[str, Any]
    distribution: Any
    candidates: list[Candidate]
    validation_metrics: evaluation.MetricSet
    test_metrics: evaluation.MetricSet | None
    holdout_metrics: evaluation.MetricSet | None
    uncertainty_profile: dict[str, Any]
    explanations: explainability.ExplanationBundle
    software_versions: dict[str, str]
    training_seconds: float
    warnings: list[str] = field(default_factory=list)

    @property
    def is_research_model(self) -> bool:
        return self.dataset.is_research_data

    def comparison_table(self) -> list[dict[str, Any]]:
        """Side-by-side validation results for every candidate."""
        rows = []
        for candidate in self.candidates:
            metrics = candidate.validation
            rows.append(
                {
                    "model": candidate.name,
                    "model_type": candidate.model_type,
                    "selected": candidate.name == self.selected_name,
                    "selectable": candidate.selectable,
                    "precision": metrics.classification.get("precision"),
                    "recall": metrics.classification.get("recall"),
                    "f1": metrics.classification.get("f1"),
                    "balanced_accuracy": metrics.classification.get("balanced_accuracy"),
                    "accuracy": metrics.classification.get("accuracy"),
                    "roc_auc": metrics.ranking.get("roc_auc"),
                    "average_precision": metrics.ranking.get("average_precision"),
                    "brier_score": metrics.calibration.get("brier_score"),
                    "confusion_matrix": metrics.confusion,
                    "training_seconds": round(candidate.training_seconds, 4),
                }
            )
        return rows

    def report(self) -> dict[str, Any]:
        return {
            "dataset": self.dataset.summary(),
            "feature_schema_version": FEATURE_SCHEMA_VERSION,
            "feature_columns": self.feature_columns,
            "selected_model": self.selected_name,
            "selected_model_type": self.selected_type,
            "selection_metric": self.config.selection_metric,
            "selection_rationale": self.selection_rationale,
            "model_comparison": self.comparison_table(),
            "validation_metrics": self.validation_metrics.as_dict(),
            "test_metrics": self.test_metrics.as_dict() if self.test_metrics else None,
            "holdout_metrics": (
                self.holdout_metrics.as_dict() if self.holdout_metrics else None
            ),
            "calibration": self.calibration.as_dict(),
            "uncertainty": self.uncertainty_notes,
            "uncertainty_profile": self.uncertainty_profile,
            "explanations": self.explanations.as_dict(),
            "training_distribution": self.distribution.as_dict(),
            "software_versions": self.software_versions,
            "training_seconds": round(self.training_seconds, 3),
            "warnings": self.warnings,
            "is_research_model": self.is_research_model,
        }


# ---------------------------------------------------------------------------
# Frames
# ---------------------------------------------------------------------------


def _rows_for(dataset: LoadedDataset, sample_ids: Sequence[str]) -> list[dict[str, Any]]:
    return [dataset.features[sample_id] for sample_id in sample_ids]


def _labels_for(dataset: LoadedDataset, sample_ids: Sequence[str]) -> list[int]:
    return [int(dataset.labels[sample_id]) for sample_id in sample_ids]


def _groups_for(dataset: LoadedDataset, sample_ids: Sequence[str]) -> list[str]:
    return [dataset.groups[sample_id] for sample_id in sample_ids]


def _frame(
    dataset: LoadedDataset, sample_ids: Sequence[str], columns: list[str]
) -> pd.DataFrame:
    return build_frame(_rows_for(dataset, sample_ids), columns)


# ---------------------------------------------------------------------------
# Candidates
# ---------------------------------------------------------------------------


def build_pipeline(
    model_type: str, layout: FeatureLayout, config: TrainingConfig, seed: int
) -> Pipeline:
    """Preprocessing plus estimator, as one object.

    They are never separated: persisting them together is what guarantees
    inference transforms a row exactly as training did.
    """
    if model_type == MODEL_TYPE_LOGISTIC_REGRESSION:
        estimator = LogisticRegression(**config.logistic_regression.estimator_kwargs(seed))
        scale = True
    elif model_type == MODEL_TYPE_RANDOM_FOREST:
        estimator = RandomForestClassifier(**config.random_forest.estimator_kwargs(seed))
        scale = False
    elif model_type == MODEL_TYPE_MAJORITY_BASELINE:
        estimator = DummyClassifier(strategy="prior", random_state=seed)
        scale = False
    else:  # pragma: no cover - guarded by the caller
        raise TrainingError(f"unknown model type {model_type!r}")

    return Pipeline(
        [("preprocess", build_preprocessor(layout, scale=scale)), ("model", estimator)]
    )


def _fit_candidate(
    *,
    name: str,
    model_type: str,
    layout: FeatureLayout,
    config: TrainingConfig,
    train_frame: pd.DataFrame,
    train_labels: list[int],
    validation_frame: pd.DataFrame,
    validation_labels: list[int],
    selectable: bool,
) -> Candidate:
    started = time.perf_counter()
    pipeline = build_pipeline(model_type, layout, config, config.seed)
    pipeline.fit(train_frame, train_labels)
    elapsed = time.perf_counter() - started
    probabilities = pipeline.predict_proba(validation_frame)[:, 1]
    metrics = evaluation.evaluate(
        partition=SPLIT_VALIDATION, labels=validation_labels, probabilities=probabilities
    )
    logger.info(
        "Candidate trained",
        extra={
            "context": {
                "model": name,
                "seconds": round(elapsed, 3),
                "validation_average_precision": metrics.ranking.get("average_precision"),
            }
        },
    )
    return Candidate(
        name=name,
        model_type=model_type,
        pipeline=pipeline,
        validation=metrics,
        training_seconds=elapsed,
        selectable=selectable,
    )


def _rule_baseline(
    dataset: LoadedDataset, validation_ids: Sequence[str], validation_labels: list[int]
) -> Candidate | None:
    """The cheap pre-restore rule check, scored like a model.

    This is the bar a model has to clear. If a deterministic manifest check
    finds the same failures, the model has added nothing.
    """
    if not dataset.rules:
        return None
    probabilities = [
        1.0 if dataset.rules.get(sample_id, {}).get("rule_any_finding") else 0.0
        for sample_id in validation_ids
    ]
    metrics = evaluation.evaluate(
        partition=SPLIT_VALIDATION, labels=validation_labels, probabilities=probabilities
    )
    return Candidate(
        name="deterministic_rule_baseline",
        model_type=MODEL_TYPE_RULE_BASELINE,
        pipeline=None,
        validation=metrics,
        selectable=False,
        notes=[
            "Not a learned model: predicts failure when any deterministic "
            "pre-restore rule fires. Included so a model's contribution can be "
            "measured against evidence that was already available for free."
        ],
    )


# ---------------------------------------------------------------------------
# Selection
# ---------------------------------------------------------------------------

SELECTION_POLICY = (
    "Among the learned candidates, select the highest {metric} on the validation "
    "split. Ties within 0.01 are broken toward higher recall of confirmed restore "
    "failures, then toward logistic regression as the simpler and cheaper model. "
    "Accuracy is never a selection criterion, and the held-out test split is not "
    "consulted."
)
TIE_MARGIN = 0.01


def select_candidate(
    candidates: list[Candidate], metric: str
) -> tuple[Candidate, str]:
    """Apply the documented selection policy."""
    learned = [
        candidate
        for candidate in candidates
        if candidate.selectable and candidate.pipeline is not None
    ]
    if not learned:
        raise TrainingError("no selectable candidate was trained")

    def score(candidate: Candidate) -> float | None:
        return candidate.validation.score(metric)

    scored = [candidate for candidate in learned if score(candidate) is not None]
    rationale_parts = [SELECTION_POLICY.format(metric=metric)]

    if not scored:
        # Every score was undefined, which happens on a single-class
        # validation split. Validation is checked for both classes before
        # training starts, so this is a belt-and-braces path.
        chosen = next(
            (c for c in learned if c.model_type == MODEL_TYPE_LOGISTIC_REGRESSION),
            learned[0],
        )
        rationale_parts.append(
            f"No candidate produced a defined {metric}, so the simpler model was "
            "chosen by default. Treat this model as unevaluated."
        )
        return chosen, " ".join(rationale_parts)

    best = max(scored, key=lambda candidate: score(candidate) or 0.0)
    best_score = score(best) or 0.0
    close = [
        candidate
        for candidate in scored
        if abs((score(candidate) or 0.0) - best_score) <= TIE_MARGIN
    ]
    if len(close) > 1:
        close.sort(
            key=lambda candidate: (
                -(candidate.validation.classification.get("recall") or 0.0),
                0 if candidate.model_type == MODEL_TYPE_LOGISTIC_REGRESSION else 1,
            )
        )
        chosen = close[0]
        rationale_parts.append(
            f"{len(close)} candidates were within {TIE_MARGIN} of the best {metric}; "
            f"{chosen.name} was chosen on recall and simplicity."
        )
    else:
        chosen = best
        rationale_parts.append(
            f"{chosen.name} had the highest validation {metric} ({best_score:.4f})."
        )

    # State plainly whether the chosen model beat the free alternatives.
    for other in candidates:
        if other is chosen or other.selectable:
            continue
        other_score = other.validation.score(metric)
        if other_score is None:
            continue
        verdict = "above" if (score(chosen) or 0.0) > other_score else "not above"
        rationale_parts.append(
            f"Its {metric} is {verdict} the {other.name} ({other_score:.4f})."
        )
    return chosen, " ".join(rationale_parts)


# ---------------------------------------------------------------------------
# The run
# ---------------------------------------------------------------------------


def software_versions() -> dict[str, str]:
    return {
        "python": platform.python_version(),
        "scikit_learn": sklearn.__version__,
        "numpy": np.__version__,
        "pandas": pd.__version__,
        "feature_schema": FEATURE_SCHEMA_VERSION,
    }


def train(dataset: LoadedDataset, config: TrainingConfig) -> TrainingResult:
    """Run the full pipeline and return everything needed to persist it."""
    started = time.perf_counter()
    warnings = validate_for_training(
        dataset, include_policy_features=config.include_policy_features
    )

    columns = default_feature_columns(include_policy=config.include_policy_features)
    layout = feature_layout(columns)

    train_ids = dataset.split_ids(SPLIT_TRAIN)
    validation_ids = dataset.split_ids(SPLIT_VALIDATION)
    test_ids = dataset.split_ids(SPLIT_TEST)
    holdout_ids = dataset.split_ids(SPLIT_HOLDOUT)

    train_frame = _frame(dataset, train_ids, columns)
    validation_frame = _frame(dataset, validation_ids, columns)
    assert_finite(train_frame, layout.numeric)
    assert_finite(validation_frame, layout.numeric)

    train_labels = _labels_for(dataset, train_ids)
    validation_labels = _labels_for(dataset, validation_ids)
    train_groups = _groups_for(dataset, train_ids)

    distribution = describe_training_data(train_frame, layout)

    candidates: list[Candidate] = [
        _fit_candidate(
            name="majority_class_baseline",
            model_type=MODEL_TYPE_MAJORITY_BASELINE,
            layout=layout,
            config=config,
            train_frame=train_frame,
            train_labels=train_labels,
            validation_frame=validation_frame,
            validation_labels=validation_labels,
            selectable=False,
        ),
        _fit_candidate(
            name="logistic_regression",
            model_type=MODEL_TYPE_LOGISTIC_REGRESSION,
            layout=layout,
            config=config,
            train_frame=train_frame,
            train_labels=train_labels,
            validation_frame=validation_frame,
            validation_labels=validation_labels,
            selectable=True,
        ),
        _fit_candidate(
            name="random_forest",
            model_type=MODEL_TYPE_RANDOM_FOREST,
            layout=layout,
            config=config,
            train_frame=train_frame,
            train_labels=train_labels,
            validation_frame=validation_frame,
            validation_labels=validation_labels,
            selectable=True,
        ),
    ]
    candidates[0].notes.append(
        "Predicts the training class prior for every backup. Any model that does "
        "not beat this has learned nothing."
    )
    rule = _rule_baseline(dataset, validation_ids, validation_labels)
    if rule is not None:
        candidates.append(rule)

    chosen, rationale = select_candidate(candidates, config.selection_metric)
    logger.info(
        "Candidate selected",
        extra={"context": {"model": chosen.name, "metric": config.selection_metric}},
    )

    outcome = calibration_module.calibrate(
        estimator=chosen.pipeline,
        frame=validation_frame,
        labels=validation_labels,
        config=config.calibration,
        groups=_groups_for(dataset, validation_ids),
    )
    operational = outcome.estimator if outcome.applied else chosen.pipeline
    if not outcome.applied:
        warnings.append(f"probabilities are uncalibrated: {outcome.reason}")

    ensemble, uncertainty_notes = uncertainty.fit_ensemble(
        build_member=lambda member_seed: build_pipeline(
            chosen.model_type, layout, config, member_seed
        ),
        frame=train_frame,
        labels=train_labels,
        groups=train_groups,
        config=config.uncertainty,
        seed=config.seed,
    )
    if ensemble is None:
        warnings.append(
            "no uncertainty ensemble was fitted: "
            f"{uncertainty_notes.get('reason', 'unknown reason')}"
        )

    validation_probabilities = operational.predict_proba(validation_frame)[:, 1]
    validation_metrics = evaluation.evaluate(
        partition=SPLIT_VALIDATION,
        labels=validation_labels,
        probabilities=validation_probabilities,
    )

    explanations = explainability.build_explanations(
        chosen.pipeline,
        chosen.model_type,
        columns,
        validation_frame=validation_frame,
        validation_labels=validation_labels,
        seed=config.seed,
    )

    # --- the test split is read here, once, and never before --------------
    test_metrics = None
    uncertainty_profile: dict[str, Any] = {
        "available": False,
        "reason": "no test split was available",
    }
    if test_ids:
        test_frame = _frame(dataset, test_ids, columns)
        assert_finite(test_frame, layout.numeric)
        test_labels = _labels_for(dataset, test_ids)
        test_probabilities = operational.predict_proba(test_frame)[:, 1]
        test_metrics = evaluation.evaluate(
            partition=SPLIT_TEST, labels=test_labels, probabilities=test_probabilities
        )
        if ensemble is not None:
            scores = [item.uncertainty_score for item in ensemble.predict(test_frame)]
            uncertainty_profile = evaluation.uncertainty_error_profile(
                test_labels, list(test_probabilities), scores
            )
        else:
            uncertainty_profile = {
                "available": False,
                "reason": "no uncertainty ensemble was fitted",
            }

    holdout_metrics = None
    if holdout_ids:
        holdout_frame = _frame(dataset, holdout_ids, columns)
        assert_finite(holdout_frame, layout.numeric)
        holdout_labels = _labels_for(dataset, holdout_ids)
        holdout_metrics = evaluation.evaluate(
            partition=SPLIT_HOLDOUT,
            labels=holdout_labels,
            probabilities=operational.predict_proba(holdout_frame)[:, 1],
        )

    elapsed = time.perf_counter() - started
    result = TrainingResult(
        config=config,
        dataset=dataset,
        feature_columns=columns,
        layout=layout,
        selected_name=chosen.name,
        selected_type=chosen.model_type,
        selection_rationale=rationale,
        pipeline=chosen.pipeline,
        calibrated=operational,
        calibration=outcome,
        ensemble=ensemble,
        uncertainty_notes=uncertainty_notes,
        distribution=distribution,
        candidates=candidates,
        validation_metrics=validation_metrics,
        test_metrics=test_metrics,
        holdout_metrics=holdout_metrics,
        uncertainty_profile=uncertainty_profile,
        explanations=explanations,
        software_versions=software_versions(),
        training_seconds=elapsed,
        warnings=warnings,
    )
    if not dataset.is_research_data:
        result.warnings.insert(
            0,
            "this model was trained on a test fixture, not on executed backup and "
            "recovery-verification outcomes; it cannot be activated and its metrics "
            "are not research results",
        )
    logger.info(
        "Training complete",
        extra={
            "context": {
                "dataset_version": dataset.dataset_version,
                "selected": chosen.name,
                "seconds": round(elapsed, 3),
                "research_model": dataset.is_research_data,
            }
        },
    )
    return result


__all__ = [
    "Candidate",
    "SELECTION_POLICY",
    "TrainingError",
    "TrainingResult",
    "build_pipeline",
    "select_candidate",
    "software_versions",
    "train",
]
