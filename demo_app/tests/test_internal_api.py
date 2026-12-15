"""Internal coordination endpoints: token enforcement and pause/resume.

Mounted on a bare FastAPI app so no database or object storage is needed.
"""
from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import internal_api
from app.config import get_settings
from app.write_gate import WriteGate

TOKEN = "test-internal-token"


@pytest.fixture()
def client(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "internal_api_token", TOKEN)
    # A fresh gate per test keeps them independent.
    monkeypatch.setattr(internal_api, "write_gate", WriteGate())

    app = FastAPI()
    app.include_router(internal_api.router)
    with TestClient(app) as test_client:
        yield test_client


def auth():
    return {"X-Internal-Token": TOKEN}


def test_pause_requires_a_token(client) -> None:
    assert client.post("/internal/write-pause", json={}).status_code == 401


def test_pause_rejects_a_wrong_token(client) -> None:
    response = client.post(
        "/internal/write-pause", json={}, headers={"X-Internal-Token": "wrong"}
    )
    assert response.status_code == 401


def test_status_requires_a_token(client) -> None:
    assert client.get("/internal/write-pause").status_code == 401


def test_pause_then_resume(client) -> None:
    paused = client.post(
        "/internal/write-pause",
        json={"lease_seconds": 60, "drain_timeout_seconds": 5, "reason": "backup BK-001"},
        headers=auth(),
    )
    assert paused.status_code == 200, paused.text
    token = paused.json()["token"]
    assert paused.json()["lease_expires_at"]

    status = client.get("/internal/write-pause", headers=auth()).json()
    assert status["paused"] is True
    assert status["reason"] == "backup BK-001"

    resumed = client.post("/internal/write-resume", json={"token": token}, headers=auth())
    assert resumed.status_code == 204
    assert client.get("/internal/write-pause", headers=auth()).json()["paused"] is False


def test_double_pause_returns_409(client) -> None:
    client.post("/internal/write-pause", json={}, headers=auth())
    second = client.post("/internal/write-pause", json={}, headers=auth())
    assert second.status_code == 409


def test_resume_with_a_bad_token_returns_409(client) -> None:
    client.post("/internal/write-pause", json={}, headers=auth())
    response = client.post("/internal/write-resume", json={"token": "nope"}, headers=auth())
    assert response.status_code == 409


def test_lease_seconds_are_validated(client) -> None:
    assert (
        client.post("/internal/write-pause", json={"lease_seconds": 0}, headers=auth()).status_code
        == 422
    )
    assert (
        client.post(
            "/internal/write-pause", json={"lease_seconds": 999999}, headers=auth()
        ).status_code
        == 422
    )


def test_endpoints_are_hidden_from_the_public_schema(client) -> None:
    schema = client.get("/openapi.json").json()
    assert not any(path.startswith("/internal") for path in schema.get("paths", {}))


def test_coordination_is_disabled_when_no_token_is_configured(monkeypatch) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "internal_api_token", "")
    monkeypatch.setattr(internal_api, "write_gate", WriteGate())
    app = FastAPI()
    app.include_router(internal_api.router)
    with TestClient(app) as test_client:
        response = test_client.post(
            "/internal/write-pause", json={}, headers={"X-Internal-Token": "anything"}
        )
        assert response.status_code == 503
