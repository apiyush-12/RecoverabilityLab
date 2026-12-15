"""The preprocessing pipeline, and the training-distribution record.

Preprocessing is fitted on the training split only, then applied unchanged
to validation, test and inference. It travels inside the persisted model
artifact, so there is no way for inference to use a different transform
from the one the model was fitted under.

Missing values are imputed with the training median, and a companion
indicator column records that the value was missing. That matters here:
``previous_verification_failure_rate`` is null because an application has
never been verified, not because a measurement was dropped, and the
indicator lets a model use "no history" as information rather than being
handed a median that implies history exists.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import numpy as np
import pandas as pd
from sklearn.compose import ColumnTransformer
from sklearn.impute import SimpleImputer
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import OneHotEncoder, StandardScaler

from app.research.schema import POLICY_FEATURES, PREDICTOR_FEATURES, spec_for

# Stand-in for a missing categorical value. Encoded as its own level so
# "unknown" is a category the model can use rather than a silent default.
MISSING_CATEGORY = "__missing__"


class PreprocessingError(ValueError):
    """Raised when input data cannot be preprocessed as configured."""


@dataclass
class FeatureLayout:
    """Which selected columns are numeric and which are categorical."""

    numeric: list[str] = field(default_factory=list)
    categorical: list[str] = field(default_factory=list)

    @property
    def all_columns(self) -> list[str]:
        # Order is fixed and recorded; inference rebuilds frames in it.
        return [*self.numeric, *self.categorical]


def feature_layout(columns: list[str]) -> FeatureLayout:
    """Split selected feature names by kind, using the Phase 4 schema."""
    layout = FeatureLayout()
    for name in columns:
        spec = spec_for(name)
        if spec is None:
            raise PreprocessingError(
                f"'{name}' is not declared in the feature schema; a model may only "
                "use columns the schema approves"
            )
        if spec.kind == "numeric":
            layout.numeric.append(name)
        else:
            # Booleans are encoded as categories so that True, False and
            # "not applicable" stay three distinguishable states.
            layout.categorical.append(name)
    return layout


def build_frame(rows: list[dict[str, Any]], columns: list[str]) -> pd.DataFrame:
    """Build a frame with exactly the expected columns, in order.

    A missing column is created as all-null rather than raising, so that a
    caller supplying a partial record gets the documented missing-value
    treatment instead of a crash. A column the model does not expect is
    dropped, which is what keeps an unexpected extra field from shifting
    the feature order.
    """
    frame = pd.DataFrame(rows)
    for name in columns:
        if name not in frame.columns:
            frame[name] = None
    frame = frame[columns].copy()

    for name in columns:
        spec = spec_for(name)
        if spec is not None and spec.kind == "numeric":
            frame[name] = pd.to_numeric(frame[name], errors="coerce")
        else:
            frame[name] = frame[name].map(_as_category)
    return frame


def _as_category(value: Any) -> str:
    """Normalise a categorical cell to a string level.

    None and NaN both mean "not recorded" and must land on the same level;
    letting NaN become the string "nan" would create a second, invisible
    missing category.
    """
    if value is None:
        return MISSING_CATEGORY
    if isinstance(value, float) and np.isnan(value):
        return MISSING_CATEGORY
    if isinstance(value, str) and not value.strip():
        return MISSING_CATEGORY
    return str(value)


def assert_finite(frame: pd.DataFrame, numeric: list[str]) -> None:
    """Reject infinities outright.

    A percentage change computed against a zero denominator should already
    be null by the time it reaches here. An infinity means something
    upstream divided by zero anyway, and imputing it would hide the bug.
    """
    for name in numeric:
        column = frame[name]
        if np.isinf(column.to_numpy(dtype="float64", na_value=np.nan)).any():
            raise PreprocessingError(
                f"feature '{name}' contains an infinite value. A percentage change "
                "against a zero baseline must be recorded as missing, not as "
                "infinity."
            )


def build_preprocessor(layout: FeatureLayout, *, scale: bool) -> ColumnTransformer:
    """Assemble the column transformer.

    ``scale`` is on for logistic regression, which needs comparable
    magnitudes, and off for the forest, which does not care and whose
    feature importances are easier to read unscaled.
    """
    numeric_steps: list[tuple[str, Any]] = [
        ("impute", SimpleImputer(strategy="median", add_indicator=True))
    ]
    if scale:
        numeric_steps.append(("scale", StandardScaler()))
    numeric_pipeline = Pipeline(numeric_steps)

    # No imputer on this branch: build_frame has already mapped every
    # unrecorded value onto MISSING_CATEGORY, so there is nothing left for
    # an imputer to do and a second mechanism would only be a second place
    # for the two paths to disagree.
    categorical_pipeline = Pipeline(
        [
            # handle_unknown="ignore" is what lets inference survive a
            # category that did not exist at training time: the row encodes
            # to all zeros for that feature instead of raising. The
            # unfamiliar value is reported separately as an input-quality
            # flag, so it is handled rather than hidden.
            ("encode", OneHotEncoder(handle_unknown="ignore", sparse_output=False)),
        ]
    )

    transformers: list[tuple[str, Any, list[str]]] = []
    if layout.numeric:
        transformers.append(("numeric", numeric_pipeline, layout.numeric))
    if layout.categorical:
        transformers.append(("categorical", categorical_pipeline, layout.categorical))
    if not transformers:
        raise PreprocessingError("no features were selected for preprocessing")

    return ColumnTransformer(transformers=transformers, remainder="drop")


# ---------------------------------------------------------------------------
# What the training data looked like
# ---------------------------------------------------------------------------


@dataclass
class TrainingDistribution:
    """Ranges and categories observed during training.

    Stored with the model and used at inference to flag an input unlike
    anything the model was fitted on. These are indicators of unfamiliarity,
    not a statistical test for distribution shift.
    """

    numeric_ranges: dict[str, dict[str, float]] = field(default_factory=dict)
    categories: dict[str, list[str]] = field(default_factory=dict)
    missing_rates: dict[str, float] = field(default_factory=dict)
    row_count: int = 0

    def as_dict(self) -> dict[str, Any]:
        return {
            "numeric_ranges": self.numeric_ranges,
            "categories": self.categories,
            "missing_rates": self.missing_rates,
            "row_count": self.row_count,
        }


def describe_training_data(frame: pd.DataFrame, layout: FeatureLayout) -> TrainingDistribution:
    distribution = TrainingDistribution(row_count=int(len(frame)))
    for name in layout.numeric:
        column = pd.to_numeric(frame[name], errors="coerce").dropna()
        if column.empty:
            continue
        distribution.numeric_ranges[name] = {
            "min": float(column.min()),
            "max": float(column.max()),
            "mean": float(column.mean()),
            "p05": float(column.quantile(0.05)),
            "p95": float(column.quantile(0.95)),
        }
    for name in layout.categorical:
        values = sorted({str(value) for value in frame[name].dropna().unique()})
        distribution.categories[name] = values
    for name in layout.all_columns:
        if name in layout.numeric:
            missing = int(pd.to_numeric(frame[name], errors="coerce").isna().sum())
        else:
            missing = int((frame[name] == MISSING_CATEGORY).sum())
        distribution.missing_rates[name] = (
            round(missing / len(frame), 6) if len(frame) else 0.0
        )
    return distribution


def default_feature_columns(*, include_policy: bool = False) -> list[str]:
    """The predictor allowlist, in a fixed order."""
    columns = [spec.name for spec in PREDICTOR_FEATURES]
    if include_policy:
        columns += [spec.name for spec in POLICY_FEATURES]
    return columns


__all__ = [
    "FeatureLayout",
    "MISSING_CATEGORY",
    "PreprocessingError",
    "TrainingDistribution",
    "assert_finite",
    "build_frame",
    "build_preprocessor",
    "default_feature_columns",
    "describe_training_data",
    "feature_layout",
]
