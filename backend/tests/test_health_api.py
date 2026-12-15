"""Tests for health and system status endpoints."""
from __future__ import annotations

from app.schemas.application import CheckResult


def test_health_reports_backend_and_control_database(client) -> None:
    response = client.get("/api/v1/health")
    assert response.status_code == 200
    body = response.json()
    assert body["service"] == "recoverabilitylab-control-plane"
    assert body["checks"]["backend"] == "healthy"
    assert body["checks"]["control_database"] == "healthy"
    assert body["status"] == "healthy"


def test_system_status_reports_every_service(client, monkeypatch) -> None:
    """All five services must appear, using the real probe result values."""
    from app.services import probes

    monkeypatch.setattr(
        probes,
        "check_postgres",
        lambda conn: CheckResult(name="postgresql", status="healthy", detail="stub", latency_ms=1.0),
    )
    monkeypatch.setattr(
        probes,
        "check_object_storage",
        lambda conn, bucket: CheckResult(
            name="object_storage", status="healthy", detail="stub", latency_ms=1.0
        ),
    )
    monkeypatch.setattr(
        probes,
        "check_http_health",
        lambda url, name="application_health": CheckResult(
            name=name, status="healthy", detail="stub", latency_ms=1.0
        ),
    )

    response = client.get("/api/v1/system/status")
    assert response.status_code == 200
    body = response.json()
    assert set(body["services"]) == {
        "backend",
        "control_database",
        "postgresql",
        "object_storage",
        "demo_application",
    }
    assert body["overall_status"] == "healthy"
    assert body["registered_applications"] == 0


def test_system_status_detects_unavailable_service(client, monkeypatch) -> None:
    """An unreachable dependency must degrade the reported status."""
    from app.services import probes

    monkeypatch.setattr(
        probes,
        "check_postgres",
        lambda conn: CheckResult(name="postgresql", status="healthy", detail="stub"),
    )
    monkeypatch.setattr(
        probes,
        "check_object_storage",
        lambda conn, bucket: CheckResult(
            name="object_storage", status="unhealthy", detail="connection refused"
        ),
    )
    monkeypatch.setattr(
        probes,
        "check_http_health",
        lambda url, name="application_health": CheckResult(
            name=name, status="healthy", detail="stub"
        ),
    )

    body = client.get("/api/v1/system/status").json()
    assert body["services"]["object_storage"] == "unhealthy"
    assert body["overall_status"] == "degraded"


def test_registered_application_count_is_real(client, registration_payload, monkeypatch) -> None:
    from app.services import probes

    for name, value in (
        ("check_postgres", lambda conn: CheckResult(name="postgresql", status="healthy", detail="s")),
        (
            "check_object_storage",
            lambda conn, bucket: CheckResult(name="object_storage", status="healthy", detail="s"),
        ),
        (
            "check_http_health",
            lambda url, name="application_health": CheckResult(name=name, status="healthy", detail="s"),
        ),
    ):
        monkeypatch.setattr(probes, name, value)

    client.post("/api/v1/applications", json=registration_payload)
    assert client.get("/api/v1/system/status").json()["registered_applications"] == 1


def test_unreachable_host_probe_reports_unhealthy() -> None:
    """A real probe against a closed port must report unhealthy, not success."""
    from app.services import probes

    result = probes.check_http_health("http://127.0.0.1:1/health", name="demo_application")
    assert result.status == "unhealthy"
