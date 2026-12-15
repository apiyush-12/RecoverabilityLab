"""Estimated verification duration, in seconds, with provenance.

The estimate is a planning input. It is the expected *sandbox verification
time*: restoring and validating a backup in the isolated lab. It is not a
production recovery time objective and must not be read as one.

Order of preference, each method recorded on the estimate:

1. ``HISTORICAL_MEDIAN_APPLICATION``: median duration of the application's
   own recent conclusive verifications, when at least
   ``SCHEDULING_MIN_HISTORY_SAMPLES`` exist.
2. ``HISTORICAL_MEDIAN_ALL_APPLICATIONS``: the same across every
   application, when the application itself has too little history.
3. ``SIZE_BASED_DEVELOPMENT_ESTIMATE``: fixed setup overhead plus a size
   and object-count term. The constants are configurable development
   defaults, flagged as such; they are not measurements.
4. ``CONSERVATIVE_DEVELOPMENT_DEFAULT``: a single configured value when
   even the size is unknown.

Only verifications that *completed before the estimate is made* are read.
A backup's own future verification can never inform its estimate, because
it has not happened yet. ERROR and INTERRUPTED runs are excluded from the
history: a run that stopped early would make every estimate too optimistic.

Every estimate is raised to the policy's minimum and capped at the hard
per-verification timeout, since no verification can run longer than that.
"""
from __future__ import annotations

import math
import statistics
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Iterable, Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import VerificationRun
from app.models.enums import VERIFICATION_FAILED, VERIFICATION_PASSED
from app.scheduling.scoring import MIN_COST_SECONDS

METHOD_APPLICATION_MEDIAN = "HISTORICAL_MEDIAN_APPLICATION"
METHOD_GLOBAL_MEDIAN = "HISTORICAL_MEDIAN_ALL_APPLICATIONS"
METHOD_SIZE_BASED = "SIZE_BASED_DEVELOPMENT_ESTIMATE"
METHOD_DEFAULT = "CONSERVATIVE_DEVELOPMENT_DEFAULT"
METHOD_TRAINING_SPLIT_MEDIAN = "TRAINING_SPLIT_MEDIAN"

FLAG_INSUFFICIENT_HISTORY = "INSUFFICIENT_HISTORY"
FLAG_DEVELOPMENT_DEFAULT = "DEVELOPMENT_DEFAULT_CONSTANTS"
FLAG_RAISED_TO_MINIMUM = "RAISED_TO_POLICY_MINIMUM"
FLAG_CAPPED_AT_TIMEOUT = "CAPPED_AT_HARD_TIMEOUT"
FLAG_INVALID_HISTORY_IGNORED = "INVALID_HISTORY_VALUES_IGNORED"
FLAG_SIZE_UNKNOWN = "BACKUP_SIZE_UNKNOWN"
FLAG_GLOBAL_HISTORY = "APPLICATION_HISTORY_INSUFFICIENT_USED_GLOBAL"

# The control plane waits this long past the worker's own timeout before
# giving up on a run (see services.verification._follow).
POLL_MARGIN_SECONDS = 120


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


@dataclass(frozen=True)
class CostEstimate:
    estimated_duration_seconds: float
    estimation_method: str
    relevant_historical_sample_count: int
    cost_quality_flags: tuple[str, ...]
    estimation_timestamp: datetime

    def as_dict(self) -> dict[str, Any]:
        return {
            "estimated_duration_seconds": self.estimated_duration_seconds,
            "estimation_method": self.estimation_method,
            "relevant_historical_sample_count": self.relevant_historical_sample_count,
            "cost_quality_flags": list(self.cost_quality_flags),
            "estimation_timestamp": self.estimation_timestamp.isoformat(),
        }


@dataclass(frozen=True)
class HistoricalDuration:
    application_id: str
    duration_seconds: float
    completed_at: datetime


@dataclass
class DurationHistory:
    """Conclusive verification durations finished strictly before ``as_of``."""

    as_of: datetime
    samples: list[HistoricalDuration] = field(default_factory=list)
    invalid_count: int = 0

    def for_application(self, application_id: str, window: int) -> list[float]:
        values = [s.duration_seconds for s in self.samples if s.application_id == application_id]
        return values[:window]

    def overall(self, window: int) -> list[float]:
        return [s.duration_seconds for s in self.samples][:window]


def _valid_duration(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
        and float(value) > 0
    )


def load_history(session: Session, as_of: datetime) -> DurationHistory:
    """Read conclusive verification durations, newest first, bounded by ``as_of``."""
    as_of = _aware(as_of) or _utcnow()
    rows = session.execute(
        select(VerificationRun.application_id, VerificationRun.duration_seconds,
               VerificationRun.completed_at)
        .where(
            VerificationRun.status.in_((VERIFICATION_PASSED, VERIFICATION_FAILED)),
            VerificationRun.completed_at.is_not(None),
            VerificationRun.completed_at < as_of,
        )
        .order_by(VerificationRun.completed_at.desc(), VerificationRun.verification_id.desc())
    ).all()
    history = DurationHistory(as_of=as_of)
    for application_id, duration, completed_at in rows:
        if not _valid_duration(duration):
            history.invalid_count += 1
            continue
        history.samples.append(
            HistoricalDuration(application_id, float(duration), _aware(completed_at))
        )
    return history


def _finish(
    raw: float,
    method: str,
    samples: int,
    flags: list[str],
    *,
    minimum_seconds: float,
    as_of: datetime,
) -> CostEstimate:
    settings = get_settings()
    ceiling = float(settings.verification_timeout_seconds + POLL_MARGIN_SECONDS)
    floor = max(float(minimum_seconds), MIN_COST_SECONDS)
    value = float(raw) if _valid_duration(raw) else floor
    if value < floor:
        value = floor
        flags.append(FLAG_RAISED_TO_MINIMUM)
    if value > ceiling:
        value = ceiling
        flags.append(FLAG_CAPPED_AT_TIMEOUT)
    return CostEstimate(
        estimated_duration_seconds=round(value, 1),
        estimation_method=method,
        relevant_historical_sample_count=samples,
        cost_quality_flags=tuple(dict.fromkeys(flags)),
        estimation_timestamp=as_of,
    )


def size_based_estimate(total_size_bytes: Any, file_count: Any) -> float | None:
    """Overhead + bytes / throughput + objects x per-object time. Dev constants."""
    settings = get_settings()
    if not _valid_duration(total_size_bytes) and total_size_bytes != 0:
        return None
    size = float(total_size_bytes or 0)
    objects = float(file_count) if _valid_duration(file_count) else 0.0
    throughput = max(float(settings.scheduling_throughput_bytes_per_second), 1.0)
    return (
        float(settings.scheduling_setup_overhead_seconds)
        + size / throughput
        + objects * float(settings.scheduling_per_object_seconds)
    )


def estimate_from_history(
    history: DurationHistory,
    *,
    application_id: str,
    total_size_bytes: Any,
    file_count: Any,
    minimum_seconds: float,
) -> CostEstimate:
    """Pure estimate from a pre-loaded history. Used for every candidate."""
    settings = get_settings()
    window = max(1, settings.scheduling_history_window)
    needed = max(1, settings.scheduling_min_history_samples)
    flags: list[str] = []
    if history.invalid_count:
        flags.append(FLAG_INVALID_HISTORY_IGNORED)

    own = history.for_application(application_id, window)
    if len(own) >= needed:
        return _finish(statistics.median(own), METHOD_APPLICATION_MEDIAN, len(own), flags,
                       minimum_seconds=minimum_seconds, as_of=history.as_of)
    overall = history.overall(window)
    if len(overall) >= needed:
        flags.append(FLAG_GLOBAL_HISTORY)
        return _finish(statistics.median(overall), METHOD_GLOBAL_MEDIAN, len(overall), flags,
                       minimum_seconds=minimum_seconds, as_of=history.as_of)

    flags += [FLAG_INSUFFICIENT_HISTORY, FLAG_DEVELOPMENT_DEFAULT]
    sized = size_based_estimate(total_size_bytes, file_count)
    if sized is not None:
        return _finish(sized, METHOD_SIZE_BASED, len(overall), flags,
                       minimum_seconds=minimum_seconds, as_of=history.as_of)
    flags.append(FLAG_SIZE_UNKNOWN)
    return _finish(float(settings.scheduling_default_cost_seconds), METHOD_DEFAULT,
                   len(overall), flags, minimum_seconds=minimum_seconds, as_of=history.as_of)


def estimate_for_replay(
    training_costs: Sequence[float],
    *,
    total_size_bytes: Any = None,
    file_count: Any = None,
    minimum_seconds: float = 1.0,
    as_of: datetime | None = None,
) -> CostEstimate:
    """Offline estimate from training-split durations only.

    The evaluation harness replays held-out rows; their own observed
    durations are the evaluation measurement and are never passed here.
    """
    as_of = as_of or _utcnow()
    settings = get_settings()
    valid = [float(v) for v in training_costs if _valid_duration(v)]
    flags: list[str] = []
    if len(valid) != len(training_costs):
        flags.append(FLAG_INVALID_HISTORY_IGNORED)
    if len(valid) >= max(1, settings.scheduling_min_history_samples):
        return _finish(statistics.median(valid), METHOD_TRAINING_SPLIT_MEDIAN, len(valid),
                       flags, minimum_seconds=minimum_seconds, as_of=as_of)
    flags += [FLAG_INSUFFICIENT_HISTORY, FLAG_DEVELOPMENT_DEFAULT]
    sized = size_based_estimate(total_size_bytes, file_count)
    if sized is not None:
        return _finish(sized, METHOD_SIZE_BASED, len(valid), flags,
                       minimum_seconds=minimum_seconds, as_of=as_of)
    flags.append(FLAG_SIZE_UNKNOWN)
    return _finish(float(settings.scheduling_default_cost_seconds), METHOD_DEFAULT,
                   len(valid), flags, minimum_seconds=minimum_seconds, as_of=as_of)


def actual_duration(run: VerificationRun) -> float | None:
    """Measured verification time for one finished run, for budget accounting.

    Prefers the run's own measured duration; falls back to queue-to-finish
    wall time for a run that never started (it still occupied the slot).
    """
    if _valid_duration(run.duration_seconds):
        return round(float(run.duration_seconds), 3)
    completed, queued = _aware(run.completed_at), _aware(run.queued_at)
    if completed and queued and completed >= queued:
        return round((completed - queued).total_seconds(), 3)
    return None


def median_or_none(values: Iterable[float]) -> float | None:
    cleaned = [float(v) for v in values if _valid_duration(v)]
    return statistics.median(cleaned) if cleaned else None


__all__ = [
    "CostEstimate",
    "DurationHistory",
    "METHOD_APPLICATION_MEDIAN",
    "METHOD_DEFAULT",
    "METHOD_GLOBAL_MEDIAN",
    "METHOD_SIZE_BASED",
    "METHOD_TRAINING_SPLIT_MEDIAN",
    "actual_duration",
    "estimate_for_replay",
    "estimate_from_history",
    "load_history",
    "median_or_none",
    "size_based_estimate",
]
