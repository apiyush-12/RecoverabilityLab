"""Verification cost estimation.

The estimator may only look backwards. These tests pin the order of
methods, the floor and ceiling, and that nothing after the estimate time,
and nothing from an inconclusive run, leaks into it.
"""
from __future__ import annotations

from datetime import timedelta

import pytest

from app.config import get_settings
from app.scheduling.cost_estimation import (
    METHOD_APPLICATION_MEDIAN,
    METHOD_DEFAULT,
    METHOD_GLOBAL_MEDIAN,
    METHOD_SIZE_BASED,
    METHOD_TRAINING_SPLIT_MEDIAN,
    actual_duration,
    estimate_for_replay,
    estimate_from_history,
    load_history,
)
from tests.scheduling_helpers import NOW, make_application, make_backup, make_run


@pytest.fixture()
def application(db_session):
    make_application(db_session)
    make_application(db_session, "other-app", criticality="low")
    return "invoice-management"


def _estimate(db_session, *, as_of=NOW, application_id="invoice-management", size=50_000_000,
              files=20, minimum=60):
    return estimate_from_history(
        load_history(db_session, as_of), application_id=application_id,
        total_size_bytes=size, file_count=files, minimum_seconds=minimum,
    )


def _history(db_session, durations, application_id="invoice-management", status="PASSED",
             prefix="H"):
    for index, duration in enumerate(durations):
        backup_id = f"BK-{prefix}{index}-{application_id[:3]}"
        make_backup(db_session, backup_id, application_id)
        make_run(db_session, f"VR-{prefix}{index}-{application_id[:3]}", backup_id, application_id,
                 status=status, duration=duration,
                 completed_at=NOW - timedelta(hours=index + 1))


def test_application_median_is_preferred(db_session, application):
    _history(db_session, [100.0, 200.0, 900.0])
    estimate = _estimate(db_session)
    assert estimate.estimation_method == METHOD_APPLICATION_MEDIAN
    assert estimate.estimated_duration_seconds == 200.0
    assert estimate.relevant_historical_sample_count == 3


def test_global_median_when_the_application_lacks_history(db_session, application):
    _history(db_session, [120.0, 240.0, 360.0], application_id="other-app")
    estimate = _estimate(db_session)
    assert estimate.estimation_method == METHOD_GLOBAL_MEDIAN
    assert estimate.estimated_duration_seconds == 240.0


def test_size_based_development_estimate_without_history(db_session, application):
    settings = get_settings()
    estimate = _estimate(db_session, size=200_000_000, files=40)
    expected = (settings.scheduling_setup_overhead_seconds
                + 200_000_000 / settings.scheduling_throughput_bytes_per_second
                + 40 * settings.scheduling_per_object_seconds)
    assert estimate.estimation_method == METHOD_SIZE_BASED
    assert estimate.estimated_duration_seconds == pytest.approx(expected, abs=0.1)
    assert "DEVELOPMENT_DEFAULT_CONSTANTS" in estimate.cost_quality_flags
    assert "INSUFFICIENT_HISTORY" in estimate.cost_quality_flags


def test_conservative_default_when_size_is_unknown(db_session, application):
    estimate = _estimate(db_session, size=None)
    assert estimate.estimation_method == METHOD_DEFAULT
    assert estimate.estimated_duration_seconds == get_settings().scheduling_default_cost_seconds


def test_minimum_cost_floor_is_enforced(db_session, application):
    _history(db_session, [5.0, 5.0, 5.0])
    estimate = _estimate(db_session, minimum=90)
    assert estimate.estimated_duration_seconds == 90.0
    assert "RAISED_TO_POLICY_MINIMUM" in estimate.cost_quality_flags


def test_estimate_is_capped_at_the_hard_timeout(db_session, application):
    _history(db_session, [99_999.0, 99_999.0, 99_999.0])
    estimate = _estimate(db_session)
    assert estimate.estimated_duration_seconds == get_settings().verification_timeout_seconds + 120
    assert "CAPPED_AT_HARD_TIMEOUT" in estimate.cost_quality_flags


def test_runs_after_the_estimate_time_are_never_used(db_session, application):
    """A backup's own future verification cannot inform its estimate."""
    _history(db_session, [100.0, 100.0, 100.0])
    make_backup(db_session, "BK-FUT")
    make_run(db_session, "VR-FUT", "BK-FUT", duration=5000.0,
             completed_at=NOW + timedelta(hours=1))
    history = load_history(db_session, NOW)
    assert all(sample.completed_at < NOW for sample in history.samples)
    assert _estimate(db_session).estimated_duration_seconds == 100.0


def test_inconclusive_runs_are_excluded_from_history(db_session, application):
    _history(db_session, [100.0, 100.0, 100.0])
    _history(db_session, [5.0, 5.0, 5.0, 5.0], status="ERROR", prefix="E")
    assert _estimate(db_session).estimated_duration_seconds == 100.0


def test_invalid_historical_durations_are_ignored_and_flagged(db_session, application):
    _history(db_session, [100.0, 100.0, 100.0])
    _history(db_session, [0.0], prefix="Z")
    estimate = _estimate(db_session)
    assert estimate.estimated_duration_seconds == 100.0
    assert "INVALID_HISTORY_VALUES_IGNORED" in estimate.cost_quality_flags


def test_replay_estimate_uses_training_durations_only():
    estimate = estimate_for_replay([100.0, 300.0, 200.0, float("nan")])
    assert estimate.estimation_method == METHOD_TRAINING_SPLIT_MEDIAN
    assert estimate.estimated_duration_seconds == 200.0
    assert "INVALID_HISTORY_VALUES_IGNORED" in estimate.cost_quality_flags


def test_actual_duration_prefers_the_measured_value(db_session, application):
    make_backup(db_session, "BK-A")
    run = make_run(db_session, "VR-A", "BK-A", duration=321.5)
    assert actual_duration(run) == 321.5
    run.duration_seconds = None
    # Queue-to-finish wall time: the helper queues 5 s before the run starts.
    assert actual_duration(run) == pytest.approx(326.5)
