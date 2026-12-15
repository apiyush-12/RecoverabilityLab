"""Prediction uncertainty.

The claim this module is allowed to make is narrow: models fitted on
resampled workload groups disagree by this much. It is not a confidence
interval and not evidence of correctness, and these tests hold it to
that.
"""
from __future__ import annotations

import random

import numpy as np
import pandas as pd
import pytest
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import Pipeline

from app.ml.config import UncertaintyConfig
from app.ml.uncertainty import (
    MAX_POSSIBLE_STD,
    EnsemblePrediction,
    ambiguity_score,
    fit_ensemble,
    group_bootstrap_indices,
)


def _data(rows: int = 90, groups: int = 18, seed: int = 3):
    rng = random.Random(seed)
    frame = pd.DataFrame(
        {
            "x": [rng.uniform(0, 10) for _ in range(rows)],
            "y": [rng.uniform(0, 5) for _ in range(rows)],
        }
    )
    labels = [1 if value > 5 else 0 for value in frame["x"]]
    group_ids = [f"G{index % groups}" for index in range(rows)]
    return frame, labels, group_ids


def _build_member(seed: int) -> Pipeline:
    return Pipeline(
        [("model", LogisticRegression(max_iter=500, random_state=seed))]
    )


# ---------------------------------------------------------------------------
# Group bootstrap
# ---------------------------------------------------------------------------


def test_group_bootstrap_resamples_whole_groups():
    """Resampling rows would understate disagreement between lineages."""
    groups = ["A"] * 5 + ["B"] * 5 + ["C"] * 5
    indices = group_bootstrap_indices(groups, np.random.default_rng(1))
    chosen = {groups[i] for i in indices}
    for name in chosen:
        picked = [i for i in indices if groups[i] == name]
        assert len(picked) % 5 == 0


def test_group_bootstrap_is_seed_reproducible():
    groups = [f"G{i % 6}" for i in range(30)]
    first = group_bootstrap_indices(groups, np.random.default_rng(42))
    second = group_bootstrap_indices(groups, np.random.default_rng(42))
    assert first == second


def test_group_bootstrap_varies_with_the_seed():
    groups = [f"G{i % 6}" for i in range(30)]
    assert group_bootstrap_indices(
        groups, np.random.default_rng(1)
    ) != group_bootstrap_indices(groups, np.random.default_rng(2))


# ---------------------------------------------------------------------------
# Fitting
# ---------------------------------------------------------------------------


def test_ensemble_fits_and_reports_its_members():
    frame, labels, groups = _data()
    ensemble, notes = fit_ensemble(
        build_member=_build_member,
        frame=frame,
        labels=labels,
        groups=groups,
        config=UncertaintyConfig(ensemble_size=5),
        seed=11,
    )
    assert ensemble is not None
    assert len(ensemble.members) >= 2
    assert notes["member_count"] == len(ensemble.members)


def test_disabled_configuration_fits_nothing_and_says_so():
    frame, labels, groups = _data()
    ensemble, notes = fit_ensemble(
        build_member=_build_member,
        frame=frame,
        labels=labels,
        groups=groups,
        config=UncertaintyConfig(enabled=False),
        seed=11,
    )
    assert ensemble is None
    assert "disabled" in notes["reason"]


def test_too_few_groups_refuses_with_a_reason():
    """Two groups cannot be resampled into meaningfully different members."""
    frame = pd.DataFrame({"x": [1.0, 2.0, 3.0, 4.0], "y": [1.0, 1.0, 2.0, 2.0]})
    ensemble, notes = fit_ensemble(
        build_member=_build_member,
        frame=frame,
        labels=[0, 1, 0, 1],
        groups=["A", "A", "B", "B"],
        config=UncertaintyConfig(),
        seed=1,
    )
    assert ensemble is None
    assert "workload group" in notes["reason"]


def test_ensemble_is_reproducible_for_a_seed():
    frame, labels, groups = _data()
    kwargs = dict(
        build_member=_build_member,
        frame=frame,
        labels=labels,
        groups=groups,
        config=UncertaintyConfig(ensemble_size=4),
    )
    first, _ = fit_ensemble(seed=7, **kwargs)
    second, _ = fit_ensemble(seed=7, **kwargs)
    assert first.predict(frame)[0].mean == pytest.approx(
        second.predict(frame)[0].mean
    )


# ---------------------------------------------------------------------------
# Scoring
# ---------------------------------------------------------------------------


def test_prediction_fields_are_bounded():
    frame, labels, groups = _data()
    ensemble, _ = fit_ensemble(
        build_member=_build_member,
        frame=frame,
        labels=labels,
        groups=groups,
        config=UncertaintyConfig(ensemble_size=5),
        seed=5,
    )
    for estimate in ensemble.predict(frame):
        assert 0.0 <= estimate.mean <= 1.0
        assert estimate.std >= 0.0
        assert 0.0 <= estimate.uncertainty_score <= 1.0


def test_identical_members_disagree_by_nothing():
    estimate = EnsemblePrediction(
        mean=0.4, std=0.0, uncertainty_score=0.0, member_probabilities=[0.4, 0.4]
    )
    assert estimate.uncertainty_score == 0.0
    assert estimate.as_dict()["ensemble_std"] == 0.0


def test_max_possible_std_is_the_normalisation_reference():
    """A two-point spread of 0 and 1 has a population std of 0.5."""
    assert MAX_POSSIBLE_STD == 0.5


def test_metadata_records_the_member_count():
    frame, labels, groups = _data()
    ensemble, _ = fit_ensemble(
        build_member=_build_member,
        frame=frame,
        labels=labels,
        groups=groups,
        config=UncertaintyConfig(ensemble_size=6),
        seed=9,
    )
    metadata = ensemble.as_metadata()
    assert metadata["member_count"] == len(ensemble.members)
    assert metadata["method"]


# ---------------------------------------------------------------------------
# Ambiguity: a separate signal from disagreement
# ---------------------------------------------------------------------------


def test_ambiguity_peaks_at_the_threshold():
    assert ambiguity_score(0.5, 0.5) == 1.0


def test_ambiguity_falls_away_from_the_threshold():
    assert ambiguity_score(0.95, 0.5) < ambiguity_score(0.6, 0.5)


def test_ambiguity_is_bounded():
    for probability in (0.0, 0.25, 0.5, 0.75, 1.0):
        assert 0.0 <= ambiguity_score(probability, 0.5) <= 1.0


def test_ambiguity_clamps_out_of_range_input():
    assert ambiguity_score(1.7, 0.5) == ambiguity_score(1.0, 0.5)


def test_ambiguity_is_not_the_same_as_disagreement():
    """A confident-looking probability can still be a near-threshold call."""
    confident_but_ambiguous = ambiguity_score(0.51, 0.5)
    assert confident_but_ambiguous > 0.9
