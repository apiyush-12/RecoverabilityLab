"""Prediction uncertainty by grouped bootstrap ensemble.

The method: refit the selected model family several times, each on a
bootstrap resample of the training **workload groups**, then look at how
much the members disagree about a given backup.

Resampling groups rather than rows is the whole point. Rows from one
workload lineage are near-duplicates of each other; resampling rows would
put most of a lineage in every member, every member would see almost the
same data, and the ensemble would agree with itself for reasons that have
nothing to do with the prediction being sound.

What this measures, and what it does not:

- It measures **model disagreement** under resampling of the training
  data. That is one source of uncertainty.
- It is **not** a confidence interval, and low disagreement is not
  evidence that a prediction is correct. Several models fitted on similar
  data are perfectly capable of being confidently wrong together.
- It is separate from **ambiguity** (a probability sitting near the
  decision threshold) and from **unfamiliarity** (an input unlike the
  training data). Those are reported as their own signals, because a
  prediction can be confident, unambiguous and still about a backup
  unlike anything the model has seen.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Sequence

import numpy as np
import pandas as pd

from app.ml.config import UncertaintyConfig
from app.models.enums import UNCERTAINTY_BOOTSTRAP_ENSEMBLE, UNCERTAINTY_NONE

logger = logging.getLogger("control_plane.ml.uncertainty")

# A probability vector in [0, 1] cannot have a standard deviation above
# 0.5, so dividing by 0.5 maps the full possible range onto [0, 1].
MAX_POSSIBLE_STD = 0.5


@dataclass
class EnsemblePrediction:
    """One backup's worth of ensemble output."""

    mean: float
    std: float
    uncertainty_score: float
    member_probabilities: list[float] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "ensemble_mean": round(self.mean, 6),
            "ensemble_std": round(self.std, 6),
            "uncertainty_score": round(self.uncertainty_score, 6),
            "member_count": len(self.member_probabilities),
        }


@dataclass
class UncertaintyEnsemble:
    """A fitted ensemble, persisted beside the operational model."""

    members: list[Any] = field(default_factory=list)
    feature_columns: list[str] = field(default_factory=list)
    method: str = UNCERTAINTY_BOOTSTRAP_ENSEMBLE
    normalisation_divisor: float = MAX_POSSIBLE_STD
    seeds: list[int] = field(default_factory=list)
    training_group_count: int = 0

    @property
    def size(self) -> int:
        return len(self.members)

    def predict(self, frame: pd.DataFrame) -> list[EnsemblePrediction]:
        """Per-row mean, disagreement and bounded uncertainty score."""
        if not self.members:
            return [
                EnsemblePrediction(mean=float("nan"), std=0.0, uncertainty_score=0.0)
                for _ in range(len(frame))
            ]
        columns = [member.predict_proba(frame)[:, 1] for member in self.members]
        matrix = np.vstack(columns)
        means = matrix.mean(axis=0)
        # Population standard deviation: this is the spread of the members
        # actually fitted, not an estimate of a wider population of models.
        stds = matrix.std(axis=0, ddof=0)
        divisor = self.normalisation_divisor or MAX_POSSIBLE_STD
        scores = np.clip(stds / divisor, 0.0, 1.0)
        return [
            EnsemblePrediction(
                mean=float(means[index]),
                std=float(stds[index]),
                uncertainty_score=float(scores[index]),
                member_probabilities=[float(column[index]) for column in columns],
            )
            for index in range(matrix.shape[1])
        ]

    def as_metadata(self) -> dict[str, Any]:
        return {
            "method": self.method,
            "member_count": self.size,
            "seeds": self.seeds,
            "normalisation_divisor": self.normalisation_divisor,
            "training_group_count": self.training_group_count,
            "interpretation": (
                "Standard deviation of member probabilities, divided by 0.5 and "
                "clipped to [0, 1]. A measure of model disagreement under "
                "resampling of training workload groups. Not a confidence "
                "interval."
            ),
        }


def group_bootstrap_indices(
    groups: Sequence[str], rng: np.random.Generator
) -> list[int]:
    """Resample whole workload groups with replacement.

    Returns row indices. A group drawn twice contributes its rows twice,
    which is what gives members genuinely different views of the data.
    """
    unique = sorted(set(groups))
    by_group: dict[str, list[int]] = {name: [] for name in unique}
    for index, name in enumerate(groups):
        by_group[name].append(index)
    drawn = rng.choice(len(unique), size=len(unique), replace=True)
    indices: list[int] = []
    for position in drawn:
        indices.extend(by_group[unique[int(position)]])
    return indices


def fit_ensemble(
    *,
    build_member,
    frame: pd.DataFrame,
    labels: Sequence[int],
    groups: Sequence[str],
    config: UncertaintyConfig,
    seed: int,
) -> tuple[UncertaintyEnsemble | None, dict[str, Any]]:
    """Fit the ensemble, or explain why it was not fitted.

    ``build_member`` takes a member seed and returns an unfitted pipeline.
    A member whose resample happens to contain one class is skipped: a
    single-class fit cannot produce a probability, and silently dropping
    its vote is better than letting it emit a constant.
    """
    notes: dict[str, Any] = {"method": UNCERTAINTY_NONE, "member_count": 0}
    if not config.enabled:
        notes["reason"] = "uncertainty estimation was disabled in the configuration"
        return None, notes

    unique_groups = sorted(set(groups))
    if len(unique_groups) < 3:
        notes["reason"] = (
            f"only {len(unique_groups)} workload group(s) in the training split; "
            "resampling groups cannot produce meaningfully different members"
        )
        return None, notes

    rng = np.random.default_rng(seed)
    members: list[Any] = []
    seeds: list[int] = []
    skipped = 0
    label_array = np.asarray(labels, dtype=int)

    for position in range(config.ensemble_size):
        member_seed = seed + 1000 + position
        indices = group_bootstrap_indices(groups, rng)
        member_labels = label_array[indices]
        if len(set(member_labels.tolist())) < 2:
            skipped += 1
            continue
        member = build_member(member_seed)
        member.fit(frame.iloc[indices], member_labels)
        members.append(member)
        seeds.append(member_seed)

    if len(members) < 2:
        notes["reason"] = (
            f"only {len(members)} ensemble member(s) could be fitted "
            f"({skipped} resample(s) contained a single class); a disagreement "
            "measure needs at least two"
        )
        return None, notes

    ensemble = UncertaintyEnsemble(
        members=members,
        feature_columns=list(frame.columns),
        normalisation_divisor=config.normalisation_divisor,
        seeds=seeds,
        training_group_count=len(unique_groups),
    )
    logger.info(
        "Uncertainty ensemble fitted",
        extra={"context": {"members": len(members), "skipped_resamples": skipped}},
    )
    notes = ensemble.as_metadata()
    notes["skipped_resamples"] = skipped
    return ensemble, notes


def ambiguity_score(probability: float, threshold: float = 0.5) -> float:
    """How close a probability sits to the decision boundary.

    1.0 exactly at the threshold, falling to 0.0 at either extreme. This
    is a different thing from model disagreement, and is reported
    separately so the two are not conflated.
    """
    probability = min(max(float(probability), 0.0), 1.0)
    span = max(threshold, 1.0 - threshold) or 1.0
    return round(max(0.0, 1.0 - abs(probability - threshold) / span), 6)


__all__ = [
    "EnsemblePrediction",
    "MAX_POSSIBLE_STD",
    "UncertaintyEnsemble",
    "ambiguity_score",
    "fit_ensemble",
    "group_bootstrap_indices",
]
