"""Control plane client and runner budget tests.

The client is exercised against a stubbed httpx transport, so nothing here
needs a running control plane.
"""
from __future__ import annotations

import httpx
import pytest

from research import control_plane as cp
from research.control_plane import (
    ControlPlaneClient,
    ControlPlaneConflict,
    ControlPlaneError,
    TimeoutError_,
)


class Recorder:
    """Stands in for ``httpx.request`` and records what was sent."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls: list[dict] = []

    def __call__(self, method, url, *, json=None, params=None, headers=None, timeout=None):
        self.calls.append(
            {
                "method": method,
                "url": url,
                "json": json,
                "params": params,
                "headers": headers or {},
            }
        )
        status, body = self.responses.pop(0) if self.responses else (200, {})
        return httpx.Response(
            status_code=status, json=body, request=httpx.Request(method, url)
        )


@pytest.fixture()
def client(monkeypatch):
    return ControlPlaneClient(base_url="http://backend:8000", token="unit-token")


def install(monkeypatch, responses):
    recorder = Recorder(responses)
    monkeypatch.setattr(cp.httpx, "request", recorder)
    return recorder


# ---------------------------------------------------------------------------
# Addressing and authentication
# ---------------------------------------------------------------------------


def test_requests_go_to_the_versioned_research_prefix(monkeypatch, client):
    recorder = install(monkeypatch, [(200, {"research_mode_enabled": True})])

    client.research_status()

    assert recorder.calls[0]["url"] == "http://backend:8000/api/v1/research/status"


def test_mutations_carry_the_internal_token(monkeypatch, client):
    recorder = install(monkeypatch, [(201, {"research_run_id": "RR-0001"})])

    client.create_run({"name": "unit"}, start=False)

    assert recorder.calls[0]["headers"]["X-Internal-Token"] == "unit-token"


def test_reads_do_not_send_the_token(monkeypatch, client):
    recorder = install(monkeypatch, [(200, {})])

    client.research_status()

    assert "X-Internal-Token" not in recorder.calls[0]["headers"]


def test_a_mutation_without_a_configured_token_is_refused(monkeypatch):
    install(monkeypatch, [(201, {})])
    tokenless = ControlPlaneClient(base_url="http://backend:8000", token="")

    with pytest.raises(ControlPlaneError) as excinfo:
        tokenless.create_run({"name": "unit"})

    assert "unauthenticated" in str(excinfo.value)


# ---------------------------------------------------------------------------
# Error mapping
# ---------------------------------------------------------------------------


def test_a_409_becomes_a_conflict(monkeypatch, client):
    install(monkeypatch, [(409, {"detail": "a research run is already running"})])

    with pytest.raises(ControlPlaneConflict):
        client.create_run({"name": "unit"})


def test_an_unexpected_status_becomes_a_control_plane_error(monkeypatch, client):
    install(monkeypatch, [(500, {"detail": "boom"})])

    with pytest.raises(ControlPlaneError):
        client.get_run("RR-0001")


def test_a_transport_failure_is_reported_as_infrastructure(monkeypatch, client):
    def explode(*args, **kwargs):
        raise httpx.ConnectError("no route to host")

    monkeypatch.setattr(cp.httpx, "request", explode)

    with pytest.raises(ControlPlaneError) as excinfo:
        client.get_run("RR-0001")

    assert "cannot reach the control plane" in str(excinfo.value)


def test_error_details_are_sanitised(monkeypatch, client):
    install(
        monkeypatch,
        [(500, {"detail": "failed: password=hunter2 while connecting"})],
    )

    with pytest.raises(ControlPlaneError) as excinfo:
        client.get_run("RR-0001")

    assert "hunter2" not in str(excinfo.value)


# ---------------------------------------------------------------------------
# Waiting
# ---------------------------------------------------------------------------


def test_waiting_returns_a_completed_backup(monkeypatch, client):
    install(
        monkeypatch,
        [
            (200, {"status": "RUNNING"}),
            (200, {"status": "COMPLETED", "backup_id": "BK-RSC-1"}),
        ],
    )
    monkeypatch.setattr(cp.time, "sleep", lambda _seconds: None)

    backup = client.wait_for_backup("BK-RSC-1", timeout=30, poll=0.01)

    assert backup["status"] == "COMPLETED"


def test_a_backup_timeout_raises_rather_than_returning_a_partial_result(
    monkeypatch, client
):
    install(monkeypatch, [(200, {"status": "RUNNING"})] * 50)
    monkeypatch.setattr(cp.time, "sleep", lambda _seconds: None)
    ticks = iter([0.0] + [100.0] * 50)
    monkeypatch.setattr(cp.time, "monotonic", lambda: next(ticks))

    with pytest.raises(TimeoutError_) as excinfo:
        client.wait_for_backup("BK-RSC-1", timeout=30, poll=0.01)

    assert "outcome is unknown" in str(excinfo.value)


def test_a_verification_timeout_raises(monkeypatch, client):
    install(monkeypatch, [(200, {"status": "RUNNING", "stage": "RESTORING"})] * 50)
    monkeypatch.setattr(cp.time, "sleep", lambda _seconds: None)
    ticks = iter([0.0] + [100.0] * 50)
    monkeypatch.setattr(cp.time, "monotonic", lambda: next(ticks))

    with pytest.raises(TimeoutError_):
        client.wait_for_verification("VR-1", timeout=30, poll=0.01)


@pytest.mark.parametrize("status", ["PASSED", "FAILED", "ERROR", "INTERRUPTED"])
def test_every_terminal_verification_status_ends_the_wait(monkeypatch, client, status):
    install(monkeypatch, [(200, {"status": status, "stage": "COMPLETED"})])
    monkeypatch.setattr(cp.time, "sleep", lambda _seconds: None)

    run = client.wait_for_verification("VR-1", timeout=30, poll=0.01)

    assert run["status"] == status


# ---------------------------------------------------------------------------
# Runner budget
# ---------------------------------------------------------------------------


def test_the_runner_stops_when_the_storage_budget_is_spent():
    from research.runner import BudgetExceeded, ResearchRunner, RunState
    from rlab_shared.research_config import parse_config

    config = parse_config(
        {
            "config_version": 1,
            "name": "unit",
            "seed": 1,
            "scenario_count": 4,
            "workload_group_count": 2,
            "workload_profiles": ["SMALL"],
            "scenario_distribution": {"HEALTHY": 1},
            "limits": {
                "max_scenarios": 10,
                "max_storage_mb": 1,
                "max_duration_minutes": 60,
                "scenario_timeout_seconds": 600,
            },
        }
    )
    state = RunState(run_id="RR-0001", config=config)
    state.bytes_generated = 5 * 1024 * 1024

    with pytest.raises(BudgetExceeded):
        ResearchRunner._check_budget(ResearchRunner.__new__(ResearchRunner), state)
