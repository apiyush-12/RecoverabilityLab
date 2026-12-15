"""Verdict vocabulary shared by every stage of a verification run.

The central distinction, and the reason these are two exception types rather
than one: a backup that cannot be restored is a *finding*, while a recovery
database that will not accept connections is a *broken experiment*. Reporting
the second as the first would quietly turn lab outages into false alarms about
production backups, which is exactly the error this project is meant to study.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

from app.safety import sanitize

# Check outcomes (mirrors the control plane's vocabulary).
PASSED = "PASSED"
FAILED = "FAILED"
ERROR = "ERROR"
SKIPPED = "SKIPPED"

# Validation levels.
LEVEL_INTEGRITY = 1
LEVEL_FILE_FORMAT = 2
LEVEL_DATABASE = 3
LEVEL_APPLICATION_CONSISTENCY = 4
LEVEL_APPLICATION_API = 5


class VerificationFailure(Exception):
    """The backup itself did not verify. This is a real finding."""

    def __init__(self, category: str, summary: str) -> None:
        super().__init__(summary)
        self.category = category
        self.summary = sanitize(summary)


class InfrastructureFailure(Exception):
    """The verification environment failed. This says nothing about the backup."""

    def __init__(self, category: str, summary: str) -> None:
        super().__init__(summary)
        self.category = category
        self.summary = sanitize(summary)


@dataclass
class CheckResult:
    check_type: str
    level: int
    name: str
    status: str
    expected: str | None = None
    actual: str | None = None
    detail: str | None = None
    items_checked: int | None = None
    items_failed: int | None = None
    duration_seconds: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "check_type": self.check_type,
            "level": self.level,
            "name": self.name,
            "status": self.status,
            "expected": sanitize(self.expected) if self.expected is not None else None,
            "actual": sanitize(self.actual) if self.actual is not None else None,
            "detail": sanitize(self.detail) if self.detail is not None else None,
            "items_checked": self.items_checked,
            "items_failed": self.items_failed,
            "duration_seconds": self.duration_seconds,
        }


@dataclass
class CheckRecorder:
    """Collects checks in order, with timing.

    Recording a check is separate from deciding the verdict: a stage records
    what it observed, and the orchestrator decides what that means. This keeps
    the evidence intact even when a run aborts early.
    """

    checks: list[CheckResult] = field(default_factory=list)

    def record(self, check: CheckResult) -> CheckResult:
        self.checks.append(check)
        return check

    def passed(self, check_type: str, level: int, name: str, **kwargs: Any) -> CheckResult:
        return self.record(CheckResult(check_type, level, name, PASSED, **kwargs))

    def failed(self, check_type: str, level: int, name: str, **kwargs: Any) -> CheckResult:
        return self.record(CheckResult(check_type, level, name, FAILED, **kwargs))

    def errored(self, check_type: str, level: int, name: str, **kwargs: Any) -> CheckResult:
        return self.record(CheckResult(check_type, level, name, ERROR, **kwargs))

    def skipped(self, check_type: str, level: int, name: str, **kwargs: Any) -> CheckResult:
        return self.record(CheckResult(check_type, level, name, SKIPPED, **kwargs))

    def counts(self) -> dict[str, int]:
        return {
            "total": len(self.checks),
            "passed": sum(1 for c in self.checks if c.status == PASSED),
            "failed": sum(1 for c in self.checks if c.status == FAILED),
            "errored": sum(1 for c in self.checks if c.status == ERROR),
            "skipped": sum(1 for c in self.checks if c.status == SKIPPED),
        }

    def has_failures(self) -> bool:
        return any(c.status == FAILED for c in self.checks)

    def to_list(self) -> list[dict[str, Any]]:
        return [c.to_dict() for c in self.checks]


class Stopwatch:
    """Measures a stage, so durations in the report are observed, not guessed."""

    def __init__(self) -> None:
        self._start = time.monotonic()

    def elapsed(self) -> float:
        return round(time.monotonic() - self._start, 3)

    def reset(self) -> None:
        self._start = time.monotonic()
