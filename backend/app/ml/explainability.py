"""Explanations: what the model weighs, and what is odd about this backup.

Two different things are produced here and they are deliberately kept
apart in the output.

**Model attribution** says what a fitted model relies on across a dataset:
coefficients, impurity importance, permutation importance. It is a
property of the model, is measured, and is reported with the method that
produced it.

**Observed indicators** say what is unusual about one specific backup
compared with the training data. They are statements about the input, not
about the model, and they carry no causal claim. "The file count fell 35
percent" is a fact. "The file count falling 35 percent will cause this
restore to fail" is not something this system can know, and nothing here
says it.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Sequence

import numpy as np
import pandas as pd

from app.ml.preprocessing import MISSING_CATEGORY, TrainingDistribution
from app.models.enums import (
    MODEL_TYPE_LOGISTIC_REGRESSION,
    MODEL_TYPE_RANDOM_FOREST,
)
from app.research.schema import spec_for

logger = logging.getLogger("control_plane.ml.explainability")

# Most indicators are not worth printing. A change has to be at least this
# large before it is called unusual.
LARGE_CHANGE_PCT = 25.0
MANY_WARNINGS = 1
# How far outside the training range a value must sit to be remarked on.
RANGE_TOLERANCE = 0.05
MAX_INDICATORS = 6


@dataclass
class ImportanceEntry:
    feature: str
    value: float
    method: str

    def as_dict(self) -> dict[str, Any]:
        return {"feature": self.feature, "value": round(self.value, 6), "method": self.method}


@dataclass
class RiskIndicator:
    """One observation about this backup's metadata."""

    feature: str
    value: Any
    description: str
    kind: str = "observed_metadata"

    def as_dict(self) -> dict[str, Any]:
        return {
            "feature": self.feature,
            "value": self.value,
            "description": self.description,
            "kind": self.kind,
        }


@dataclass
class ExplanationBundle:
    global_importance: list[dict[str, Any]] = field(default_factory=list)
    permutation_importance: list[dict[str, Any]] = field(default_factory=list)
    method_notes: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "global_importance": self.global_importance,
            "permutation_importance": self.permutation_importance,
            "method_notes": self.method_notes,
            "interpretation": (
                "Importance describes what the fitted model relies on. It is not "
                "evidence that a feature causes restore failure."
            ),
        }


def _source_feature(encoded_name: str, originals: Sequence[str]) -> str:
    """Map a transformed column back to the feature it came from.

    ColumnTransformer emits names like ``categorical__backup_method_pg_dump``
    and ``numeric__file_count``. One-hot columns are folded back onto their
    source feature so importance is reported per feature, not per level.
    """
    stripped = encoded_name.split("__", 1)[-1]
    if stripped.startswith("missingindicator_"):
        stripped = stripped[len("missingindicator_") :]
    # Longest match first: "file_count_change_pct" must not be matched by
    # "file_count".
    for name in sorted(originals, key=len, reverse=True):
        if stripped == name or stripped.startswith(f"{name}_"):
            return name
    return stripped


def _aggregate(
    encoded_names: Sequence[str],
    values: Sequence[float],
    originals: Sequence[str],
    method: str,
) -> list[ImportanceEntry]:
    totals: dict[str, float] = {}
    for name, value in zip(encoded_names, values):
        source = _source_feature(name, originals)
        totals[source] = totals.get(source, 0.0) + float(abs(value))
    entries = [
        ImportanceEntry(feature=name, value=value, method=method)
        for name, value in totals.items()
    ]
    entries.sort(key=lambda entry: entry.value, reverse=True)
    return entries


def global_importance(
    pipeline: Any, model_type: str, feature_columns: Sequence[str]
) -> list[ImportanceEntry]:
    """Importance from the fitted estimator itself.

    Returns an empty list for model families that expose nothing
    meaningful, rather than inventing a ranking.
    """
    try:
        preprocessor = pipeline.named_steps["preprocess"]
        estimator = pipeline.named_steps["model"]
        encoded = list(preprocessor.get_feature_names_out())
    except (AttributeError, KeyError):  # pragma: no cover - defensive
        return []

    if model_type == MODEL_TYPE_LOGISTIC_REGRESSION and hasattr(estimator, "coef_"):
        # Absolute standardised coefficients. Comparable because the
        # numeric branch of the pipeline scales its inputs.
        return _aggregate(
            encoded,
            np.ravel(estimator.coef_),
            feature_columns,
            "absolute_standardised_coefficient",
        )
    if model_type == MODEL_TYPE_RANDOM_FOREST and hasattr(estimator, "feature_importances_"):
        return _aggregate(
            encoded,
            estimator.feature_importances_,
            feature_columns,
            "mean_decrease_in_impurity",
        )
    return []


def permutation_report(
    pipeline: Any,
    frame: pd.DataFrame,
    labels: Sequence[int],
    *,
    seed: int,
    repeats: int = 10,
    scoring: str = "average_precision",
) -> tuple[list[ImportanceEntry], str]:
    """Permutation importance on validation data.

    Measured on data the model was not fitted on, so it reflects what the
    model actually uses to generalise rather than what it used to fit.
    Undefined on a single-class set, and says so.
    """
    from sklearn.inspection import permutation_importance

    if len(set(int(value) for value in labels)) < 2:
        return [], (
            "permutation importance was not computed: the evaluation partition "
            "contains a single class, so the score it permutes is undefined"
        )
    try:
        result = permutation_importance(
            pipeline,
            frame,
            np.asarray(labels, dtype=int),
            n_repeats=repeats,
            random_state=seed,
            scoring=scoring,
        )
    except Exception as exc:  # noqa: BLE001 - reported, not swallowed
        logger.warning(
            "Permutation importance failed",
            extra={"context": {"error": type(exc).__name__}},
        )
        return [], f"permutation importance failed ({type(exc).__name__})"

    entries = [
        ImportanceEntry(
            feature=str(column),
            value=float(result.importances_mean[index]),
            method=f"permutation_drop_in_{scoring}",
        )
        for index, column in enumerate(frame.columns)
    ]
    entries.sort(key=lambda entry: entry.value, reverse=True)
    return entries, (
        f"Permutation importance measured on the validation split over {repeats} "
        f"repeats, scored by {scoring}."
    )


def build_explanations(
    pipeline: Any,
    model_type: str,
    feature_columns: Sequence[str],
    *,
    validation_frame: pd.DataFrame | None = None,
    validation_labels: Sequence[int] | None = None,
    seed: int = 42,
) -> ExplanationBundle:
    bundle = ExplanationBundle()
    entries = global_importance(pipeline, model_type, feature_columns)
    bundle.global_importance = [entry.as_dict() for entry in entries[:20]]
    if entries:
        bundle.method_notes.append(
            f"Global importance method: {entries[0].method}. One-hot columns are "
            "summed back onto the feature they came from."
        )
    else:
        bundle.method_notes.append(
            "This model family exposes no meaningful global importance."
        )

    if validation_frame is not None and validation_labels is not None:
        permuted, note = permutation_report(
            pipeline, validation_frame, validation_labels, seed=seed
        )
        bundle.permutation_importance = [entry.as_dict() for entry in permuted[:20]]
        bundle.method_notes.append(note)
    return bundle


# ---------------------------------------------------------------------------
# Per-prediction indicators
# ---------------------------------------------------------------------------


def _describe_change(name: str, value: float) -> str | None:
    direction = "increased" if value > 0 else "decreased"
    subject = {
        "size_change_pct": "Total package size",
        "file_count_change_pct": "Object count",
        "backup_duration_change_pct": "Capture duration",
    }.get(name, name)
    return (
        f"{subject} {direction} by {abs(value):.1f} percent compared with the "
        "previous completed backup."
    )


def risk_indicators(
    features: dict[str, Any],
    distribution: TrainingDistribution | None = None,
    *,
    top_features: Sequence[str] = (),
) -> list[RiskIndicator]:
    """Observations about one backup's metadata.

    Ordered so that features the model weighs heavily come first, which
    makes the list more useful without implying that any single value
    determined the prediction.
    """
    indicators: list[RiskIndicator] = []

    for name in ("size_change_pct", "file_count_change_pct", "backup_duration_change_pct"):
        value = features.get(name)
        if isinstance(value, (int, float)) and abs(value) >= LARGE_CHANGE_PCT:
            description = _describe_change(name, float(value))
            if description:
                indicators.append(RiskIndicator(name, round(float(value), 2), description))

    warnings = features.get("warning_count")
    if isinstance(warnings, (int, float)) and warnings >= MANY_WARNINGS:
        count = int(warnings)
        indicators.append(
            RiskIndicator(
                "warning_count",
                count,
                f"The backup operation recorded {count} warning"
                f"{'s' if count != 1 else ''} during capture.",
            )
        )

    mismatches = features.get("dependency_metadata_mismatch_count")
    if isinstance(mismatches, (int, float)) and mismatches > 0:
        indicators.append(
            RiskIndicator(
                "dependency_metadata_mismatch_count",
                int(mismatches),
                f"{int(mismatches)} disagreement(s) between independent pre-restore "
                "metadata sources about this package.",
            )
        )

    if features.get("schema_version_changed") is True:
        indicators.append(
            RiskIndicator(
                "schema_version_changed",
                True,
                "The application schema fingerprint differs from the previous "
                "completed backup.",
            )
        )

    rate = features.get("previous_verification_failure_rate")
    if isinstance(rate, (int, float)) and rate > 0:
        indicators.append(
            RiskIndicator(
                "previous_verification_failure_rate",
                round(float(rate), 4),
                f"{rate:.0%} of this application's earlier verifications failed.",
            )
        )
    elif rate is None:
        indicators.append(
            RiskIndicator(
                "previous_verification_failure_rate",
                None,
                "This application has no earlier verification history, so the "
                "historical features are unavailable rather than favourable.",
                kind="missing_history",
            )
        )

    if distribution is not None:
        for name, bounds in distribution.numeric_ranges.items():
            value = features.get(name)
            if not isinstance(value, (int, float)) or isinstance(value, bool):
                continue
            span = (bounds["max"] - bounds["min"]) or 1.0
            if value > bounds["max"] + span * RANGE_TOLERANCE:
                indicators.append(
                    RiskIndicator(
                        name,
                        value,
                        f"Value {value:.4g} is above every value seen in training "
                        f"(maximum {bounds['max']:.4g}).",
                        kind="outside_training_range",
                    )
                )
            elif value < bounds["min"] - span * RANGE_TOLERANCE:
                indicators.append(
                    RiskIndicator(
                        name,
                        value,
                        f"Value {value:.4g} is below every value seen in training "
                        f"(minimum {bounds['min']:.4g}).",
                        kind="outside_training_range",
                    )
                )
        for name, known in distribution.categories.items():
            value = features.get(name)
            if value is None:
                continue
            text = str(value)
            if text != MISSING_CATEGORY and known and text not in known:
                indicators.append(
                    RiskIndicator(
                        name,
                        text,
                        f"Category {text!r} did not appear in the training data.",
                        kind="unseen_category",
                    )
                )

    ranking = {name: index for index, name in enumerate(top_features)}
    indicators.sort(key=lambda item: ranking.get(item.feature, len(ranking) + 1))
    return indicators[:MAX_INDICATORS]


def describe_feature(name: str) -> str:
    spec = spec_for(name)
    return spec.description if spec else name


__all__ = [
    "ExplanationBundle",
    "ImportanceEntry",
    "RiskIndicator",
    "build_explanations",
    "describe_feature",
    "global_importance",
    "permutation_report",
    "risk_indicators",
]
