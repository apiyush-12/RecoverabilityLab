"""Write gate unit tests: pause, drain, lease expiry and release.

These exercise the coordination primitive directly and need no running
services, so they run without Docker.
"""
from __future__ import annotations

import threading
import time
from datetime import datetime, timedelta, timezone

import pytest

from app.write_gate import (
    MAX_LEASE_SECONDS,
    PauseTimeoutError,
    WriteGate,
    WritesPausedError,
)


@pytest.fixture()
def gate() -> WriteGate:
    return WriteGate()


def test_writes_are_allowed_by_default(gate) -> None:
    with gate.write_operation():
        pass
    assert gate.status().paused is False
    assert gate.status().in_flight_writes == 0


def test_pause_blocks_new_writes(gate) -> None:
    gate.pause(lease_seconds=60, drain_timeout_seconds=1)
    assert gate.status().paused is True
    with pytest.raises(WritesPausedError):
        with gate.write_operation():
            pass


def test_resume_restores_writes(gate) -> None:
    token, _ = gate.pause(lease_seconds=60, drain_timeout_seconds=1)
    assert gate.resume(token) is True
    assert gate.status().paused is False
    with gate.write_operation():
        pass


def test_resume_with_the_wrong_token_is_refused(gate) -> None:
    gate.pause(lease_seconds=60, drain_timeout_seconds=1)
    assert gate.resume("not-the-token") is False
    assert gate.status().paused is True


def test_resume_is_idempotent(gate) -> None:
    token, _ = gate.pause(lease_seconds=60, drain_timeout_seconds=1)
    assert gate.resume(token) is True
    assert gate.resume(token) is True


def test_a_second_pause_is_rejected(gate) -> None:
    gate.pause(lease_seconds=60, drain_timeout_seconds=1)
    with pytest.raises(WritesPausedError, match="already paused"):
        gate.pause(lease_seconds=60, drain_timeout_seconds=1)


def test_pause_waits_for_an_in_flight_write_to_finish(gate) -> None:
    started = threading.Event()
    release = threading.Event()
    finished = threading.Event()

    def slow_write():
        with gate.write_operation():
            started.set()
            release.wait(timeout=5)
        finished.set()

    worker = threading.Thread(target=slow_write, daemon=True)
    worker.start()
    assert started.wait(timeout=5)
    assert gate.status().in_flight_writes == 1

    pause_done = threading.Event()

    def do_pause():
        gate.pause(lease_seconds=60, drain_timeout_seconds=5)
        pause_done.set()

    pauser = threading.Thread(target=do_pause, daemon=True)
    pauser.start()

    # The pause must not complete while the write is still running.
    assert not pause_done.wait(timeout=0.5)

    release.set()
    assert finished.wait(timeout=5)
    assert pause_done.wait(timeout=5), "pause should finish once writes drain"
    assert gate.status().in_flight_writes == 0
    worker.join(timeout=5)
    pauser.join(timeout=5)


def test_pause_times_out_if_writes_never_drain(gate) -> None:
    started = threading.Event()
    release = threading.Event()

    def stuck_write():
        with gate.write_operation():
            started.set()
            release.wait(timeout=10)

    worker = threading.Thread(target=stuck_write, daemon=True)
    worker.start()
    assert started.wait(timeout=5)

    with pytest.raises(PauseTimeoutError, match="did not finish"):
        gate.pause(lease_seconds=60, drain_timeout_seconds=0.3)

    # A failed pause must not leave the gate engaged.
    assert gate.status().paused is False

    release.set()
    worker.join(timeout=5)


def test_expired_lease_resumes_writes_automatically(gate) -> None:
    """A crashed coordinator must never leave the application read-only."""
    gate.pause(lease_seconds=1, drain_timeout_seconds=1)
    assert gate.status().paused is True

    # Force the lease into the past rather than sleeping.
    gate._lease_expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)

    assert gate.status().paused is False
    with gate.write_operation():
        pass


def test_a_new_pause_can_be_taken_after_a_lease_expires(gate) -> None:
    gate.pause(lease_seconds=1, drain_timeout_seconds=1)
    gate._lease_expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    token, expires = gate.pause(lease_seconds=60, drain_timeout_seconds=1)
    assert token and expires > datetime.now(timezone.utc)


def test_short_lease_really_expires(gate) -> None:
    """End-to-end expiry without touching internals."""
    gate.pause(lease_seconds=1, drain_timeout_seconds=1)
    time.sleep(1.1)
    assert gate.status().paused is False


def test_lease_length_is_capped(gate) -> None:
    _, expires = gate.pause(lease_seconds=MAX_LEASE_SECONDS * 10, drain_timeout_seconds=1)
    assert expires <= datetime.now(timezone.utc) + timedelta(seconds=MAX_LEASE_SECONDS + 5)


def test_status_reports_the_reason(gate) -> None:
    gate.pause(lease_seconds=60, drain_timeout_seconds=1, reason="backup BK-001")
    status = gate.status()
    assert status.reason == "backup BK-001"
    assert status.paused_at is not None


def test_in_flight_count_is_released_when_a_write_raises(gate) -> None:
    with pytest.raises(ValueError):
        with gate.write_operation():
            raise ValueError("business logic failed")
    assert gate.status().in_flight_writes == 0
    # The gate must still be usable.
    gate.pause(lease_seconds=60, drain_timeout_seconds=1)


def test_concurrent_writes_are_all_counted(gate) -> None:
    entered = threading.Barrier(4, timeout=5)
    release = threading.Event()

    def writer():
        with gate.write_operation():
            entered.wait()
            release.wait(timeout=5)

    threads = [threading.Thread(target=writer, daemon=True) for _ in range(3)]
    for thread in threads:
        thread.start()
    entered.wait()
    assert gate.status().in_flight_writes == 3
    release.set()
    for thread in threads:
        thread.join(timeout=5)
    assert gate.status().in_flight_writes == 0
