"""Tests for the application registration API."""
from __future__ import annotations


def test_registration_lifecycle(client, registration_payload) -> None:
    created = client.post("/api/v1/applications", json=registration_payload)
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["application_id"] == "invoice-management"
    assert body["created_at"] and body["updated_at"]

    listed = client.get("/api/v1/applications")
    assert listed.status_code == 200
    assert len(listed.json()) == 1

    fetched = client.get("/api/v1/applications/invoice-management")
    assert fetched.status_code == 200
    assert fetched.json()["name"] == "Invoice Management"

    patched = client.patch(
        "/api/v1/applications/invoice-management",
        json={"criticality": "critical", "description": "updated"},
    )
    assert patched.status_code == 200
    assert patched.json()["criticality"] == "critical"
    assert patched.json()["description"] == "updated"

    deleted = client.delete("/api/v1/applications/invoice-management")
    assert deleted.status_code == 204
    assert client.get("/api/v1/applications/invoice-management").status_code == 404


def test_duplicate_registration_is_rejected(client, registration_payload) -> None:
    assert client.post("/api/v1/applications", json=registration_payload).status_code == 201
    duplicate = client.post("/api/v1/applications", json=registration_payload)
    assert duplicate.status_code == 409


def test_unknown_connection_reference_is_rejected(client, registration_payload) -> None:
    payload = {**registration_payload, "database_connection_ref": "some_other_database"}
    response = client.post("/api/v1/applications", json=payload)
    assert response.status_code == 422
    assert "database_connection_ref" in response.json()["detail"]


def test_arbitrary_health_check_url_is_rejected(client, registration_payload) -> None:
    payload = {**registration_payload, "health_check_ref": "http://169.254.169.254/latest/meta-data"}
    response = client.post("/api/v1/applications", json=payload)
    assert response.status_code == 422
    assert "health_check_url" in response.json()["detail"]


def test_bucket_outside_configured_connection_is_rejected(client, registration_payload) -> None:
    payload = {**registration_payload, "storage_bucket": "someone-elses-bucket"}
    response = client.post("/api/v1/applications", json=payload)
    assert response.status_code == 422


def test_invalid_application_id_is_rejected(client, registration_payload) -> None:
    payload = {**registration_payload, "application_id": "Invalid ID!"}
    assert client.post("/api/v1/applications", json=payload).status_code == 422


def test_responses_never_contain_credentials(client, registration_payload) -> None:
    from app.config import get_settings

    settings = get_settings()
    client.post("/api/v1/applications", json=registration_payload)
    text = client.get("/api/v1/applications").text
    assert settings.demo_postgres_password not in text
    assert settings.demo_s3_secret_key not in text
    assert settings.demo_s3_access_key not in text


def test_stored_row_contains_no_credentials(client, registration_payload) -> None:
    from app.config import get_settings
    from app.db.session import SessionLocal
    from app.models import Application

    settings = get_settings()
    client.post("/api/v1/applications", json=registration_payload)
    session = SessionLocal()
    try:
        row = session.get(Application, "invoice-management")
        assert row is not None
        serialized = str({c.name: getattr(row, c.name) for c in row.__table__.columns})
    finally:
        session.close()
    assert settings.demo_postgres_password not in serialized
    assert settings.demo_s3_secret_key not in serialized


def test_operations_on_unknown_application_return_404(client) -> None:
    assert client.get("/api/v1/applications/nope").status_code == 404
    assert client.patch("/api/v1/applications/nope", json={"name": "x"}).status_code == 404
    assert client.delete("/api/v1/applications/nope").status_code == 404
    assert client.post("/api/v1/applications/nope/test-connection").status_code == 404
    assert client.get("/api/v1/applications/nope/health").status_code == 404


def test_connection_options_lists_configured_references(client) -> None:
    response = client.get("/api/v1/applications/connection-options")
    assert response.status_code == 200
    body = response.json()
    assert [c["ref"] for c in body["database_connections"]] == ["demo_postgres"]
    assert [c["ref"] for c in body["storage_connections"]] == ["demo_s3"]
    assert body["health_check_refs"] == ["demo_app_health"]
    assert "secret_key" not in response.text and "access_key" not in response.text
