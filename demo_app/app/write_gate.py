"""Application write gate used to create a coordinated backup boundary.

RecoverabilityLab asks the demonstration application to pause its mutating
operations while a coordinated backup captures the database and the object
store. This module implements that pause for real: once the gate is engaged,
mutating endpoints are rejected, and the pause call only returns after the
in-flight writes that were already running have finished.

Safety properties
-----------------
* **Leased.** A pause always carries an expiry. If the backup worker crashes
  without resuming, the lease expires and writes resume automatically, so the
  application can never be left permanently read-only.
* **Token guarded.** Only the caller that engaged the pause (or an expired
  lease) can release it, so two coordinators cannot resume each other.
* **Bounded.** Draining in-flight writes uses a caller-supplied timeout.

This mechanism is specific to this controlled MVP workload. It is not an
atomic snapshot facility for arbitrary external applications.
"""
from __future__ import annotations

import logging
import secrets
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

logger = logging.getLogger("demo_app.write_gate")

MAX_LEASE_SECONDS = 3600
DEFAULT_LEASE_SECONDS = 900


class WritesPausedError(RuntimeError):
    """Raised when a mutating operation is attempted while writes are paused."""


class PauseTimeoutError(RuntimeError):
    """Raised when in-flight writes did not drain within the timeout."""


@dataclass(frozen=True)
class GateStatus:
    paused: bool
    in_flight_writes: int
    lease_expires_at: datetime | None
    paused_at: datetime | None
    reason: str | None


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class WriteGate:
    def __init__(self) -> None:
        self._condition = threading.Condition()
        self._token: str | None = None
        self._paused_at: datetime | None = None
        self._lease_expires_at: datetime | None = None
        self._reason: str | None = None
        self._in_flight = 0

    # -- internal helpers (callers must hold the condition) ------------------

    def _expire_if_due(self) -> None:
        if self._token is None:
            return
        if self._lease_expires_at is not None and _utcnow() >= self._lease_expires_at:
            logger.warning(
                "Write pause lease expired; resuming writes automatically",
                extra={"context": {"paused_at": self._paused_at, "reason": self._reason}},
            )
            self._clear()

    def _clear(self) -> None:
        self._token = None
        self._paused_at = None
        self._lease_expires_at = None
        self._reason = None
        self._condition.notify_all()

    # -- public API ----------------------------------------------------------

    def status(self) -> GateStatus:
        with self._condition:
            self._expire_if_due()
            return GateStatus(
                paused=self._token is not None,
                in_flight_writes=self._in_flight,
                lease_expires_at=self._lease_expires_at,
                paused_at=self._paused_at,
                reason=self._reason,
            )

    def pause(
        self,
        *,
        lease_seconds: int = DEFAULT_LEASE_SECONDS,
        drain_timeout_seconds: float = 30.0,
        reason: str | None = None,
    ) -> tuple[str, datetime]:
        """Engage the gate and wait for in-flight writes to finish.

        Returns the resume token and the lease expiry. Raises
        :class:`WritesPausedError` if another pause is already active and
        :class:`PauseTimeoutError` if in-flight writes do not drain in time.
        """
        lease_seconds = max(1, min(int(lease_seconds), MAX_LEASE_SECONDS))

        with self._condition:
            self._expire_if_due()
            if self._token is not None:
                raise WritesPausedError("writes are already paused by another coordinator")

            token = secrets.token_urlsafe(24)
            self._token = token
            self._paused_at = _utcnow()
            self._lease_expires_at = self._paused_at + timedelta(seconds=lease_seconds)
            self._reason = reason
            self._condition.notify_all()

            # New writes are rejected from here on; wait for the ones already
            # running to complete so the capture boundary is clean.
            deadline = _utcnow() + timedelta(seconds=drain_timeout_seconds)
            while self._in_flight > 0:
                remaining = (deadline - _utcnow()).total_seconds()
                if remaining <= 0:
                    in_flight = self._in_flight
                    self._clear()
                    raise PauseTimeoutError(
                        f"{in_flight} in-flight write(s) did not finish within "
                        f"{drain_timeout_seconds}s; pause aborted"
                    )
                self._condition.wait(timeout=min(remaining, 0.5))

            logger.info(
                "Application writes paused",
                extra={
                    "context": {
                        "lease_expires_at": self._lease_expires_at,
                        "reason": reason,
                    }
                },
            )
            return token, self._lease_expires_at

    def resume(self, token: str) -> bool:
        """Release the pause. Returns False if the token does not match."""
        with self._condition:
            self._expire_if_due()
            if self._token is None:
                return True  # already resumed (idempotent)
            if not secrets.compare_digest(self._token, token):
                return False
            self._clear()
            logger.info("Application writes resumed")
            return True

    @contextmanager
    def write_operation(self):
        """Guard a mutating operation.

        Raises :class:`WritesPausedError` if the gate is engaged, otherwise
        counts the operation as in-flight until it finishes.
        """
        with self._condition:
            self._expire_if_due()
            if self._token is not None:
                raise WritesPausedError(
                    "application writes are temporarily paused for a coordinated backup"
                )
            self._in_flight += 1
        try:
            yield
        finally:
            with self._condition:
                self._in_flight -= 1
                self._condition.notify_all()


write_gate = WriteGate()
