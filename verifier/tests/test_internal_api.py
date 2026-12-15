"""The worker's internal API: authentication, acceptance and capacity."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app import main
from app.orchestrator import STATUS_PASSED, RunState


@pytest.fixture
def client(monkeypatch):
    # Replace the registry so tests never share state, and never start a
    # real verification thread.
    from app.registry import RunRegistry

    monkeypatch.setattr(main, "registry", RunRegistry(max_concurrent=1))
    with TestClient(main.app) as test_client:
        yield test_client


def _payload(**overrides) -> dict:
    body = {
        "verification_id": "VR-0001",
        "backup_id": "BK-0001",
        "application_id": "APP-0001",
        "repository_bucket": "recoverability-backups",
        "repository_prefix": "APP-0001/BK-0001",
        "database_sha256": "a" * 64,
        "file_count": 1,
    }
    body.update(overrides)
    return body


def test_health_needs_no_token(client):
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["service"] == "verifier"


def test_health_reveals_nothing_about_the_recovery_environment(client):
    body = client.get("/health").json()
    assert set(body) == {"status", "service", "active_runs"}


def test_internal_endpoints_require_a_token(client):
    assert client.post("/internal/verifications", json=_payload()).status_code == 401
    assert client.get("/internal/verifications/VR-0001").status_code == 401
    assert client.get("/internal/readiness").status_code == 401


def test_wrong_token_is_rejected(client):
    response = client.post(
        "/internal/verifications",
        json=_payload(),
        headers={"X-Internal-Token": "wrong"},
    )
    assert response.status_code == 401


def test_accepted_verification_returns_202(client, monkeypatch):
    def fake_execute(state: RunState) -> None:
        state.status = STATUS_PASSED

    monkeypatch.setattr(main, "execute", fake_execute)
    response = client.post(
        "/internal/verifications",
        json=_payload(),
        headers={"X-Internal-Token": "test-token"},
    )
    assert response.status_code == 202
    assert response.json()["verification_id"] == "VR-0001"


def test_result_is_readable_after_the_run_finishes(client, monkeypatch):
    def fake_execute(state: RunState) -> None:
        state.status = STATUS_PASSED
        state.backup_readable = True
        state.restore_succeeded = True
        state.application_recovered = True

    monkeypatch.setattr(main, "execute", fake_execute)
    client.post(
        "/internal/verifications",
        json=_payload(),
        headers={"X-Internal-Token": "test-token"},
    )
    # The registry keeps finished runs, so a poll arriving just after the
    # thread exits still gets the answer.
    for _ in range(200):
        body = client.get(
            "/internal/verifications/VR-0001", headers={"X-Internal-Token": "test-token"}
        ).json()
        if body["status"] == STATUS_PASSED:
            break
    assert body["status"] == STATUS_PASSED
    assert body["application_recovered"] is True


def test_duplicate_verification_id_is_rejected(client, monkeypatch):
    import threading

    gate = threading.Event()

    def fake_execute(state: RunState) -> None:
        gate.wait(timeout=5)

    monkeypatch.setattr(main, "execute", fake_execute)
    headers = {"X-Internal-Token": "test-token"}
    assert client.post("/internal/verifications", json=_payload(), headers=headers).status_code == 202
    second = client.post("/internal/verifications", json=_payload(), headers=headers)
    assert second.status_code == 409
    gate.set()


def test_a_second_concurrent_run_is_refused(client, monkeypatch):
    """One shared recovery environment means one run at a time."""
    import threading

    gate = threading.Event()

    def fake_execute(state: RunState) -> None:
        gate.wait(timeout=5)

    monkeypatch.setattr(main, "execute", fake_execute)
    headers = {"X-Internal-Token": "test-token"}
    client.post("/internal/verifications", json=_payload(), headers=headers)
    second = client.post(
        "/internal/verifications", json=_payload(verification_id="VR-0002"), headers=headers
    )
    assert second.status_code == 409
    assert "one run at a time" in second.json()["detail"]
    gate.set()


def test_unknown_verification_is_404(client):
    response = client.get(
        "/internal/verifications/VR-9999", headers={"X-Internal-Token": "test-token"}
    )
    assert response.status_code == 404


def test_worker_exposes_no_openapi_schema(client):
    assert client.get("/openapi.json").status_code == 404
    assert client.get("/docs").status_code == 404


def test_request_carries_no_credentials():
    """The control plane names a package; the worker uses its own identity."""
    fields = set(main.StartVerification.model_fields)
    assert not any(
        token in field
        for field in fields
        for token in ("password", "secret", "access_key", "token", "credential")
    )
