"""Verification endpoints and eligibility rules."""
from __future__ import annotations

import pytest

from app.db.session import SessionLocal
from app.models import Backup, VerificationRun
from app.services import verifier_client


def test_verify_queues_a_run_and_returns_202(client, completed_backup):
    response = client.post(f"/api/v1/backups/{completed_backup.backup_id}/verify")
    assert response.status_code == 202, response.text
    body = response.json()
    assert body["backup_id"] == completed_backup.backup_id
    assert body["status"] == "QUEUED"
    assert body["verification_id"].startswith("VR-")
    assert body["job_id"].startswith("JOB-")


def test_queuing_marks_the_backup_as_under_test(client, completed_backup):
    client.post(f"/api/v1/backups/{completed_backup.backup_id}/verify")
    session = SessionLocal()
    try:
        backup = session.get(Backup, completed_backup.backup_id)
        # VERIFYING is not a claim about recoverability, only that an answer
        # is being produced.
        assert backup.verification_status == "VERIFYING"
    finally:
        session.close()


def test_a_failed_backup_cannot_be_verified(client, failed_backup):
    """There is no complete package to restore."""
    response = client.post(f"/api/v1/backups/{failed_backup.backup_id}/verify")
    assert response.status_code == 422
    assert "COMPLETED" in response.json()["detail"]


def test_a_backup_with_no_manifest_cannot_be_verified(client, completed_backup):
    session = SessionLocal()
    try:
        backup = session.get(Backup, completed_backup.backup_id)
        backup.manifest_location = None
        session.commit()
    finally:
        session.close()
    response = client.post(f"/api/v1/backups/{completed_backup.backup_id}/verify")
    assert response.status_code == 422
    assert "manifest" in response.json()["detail"]


def test_a_second_verification_is_refused_while_one_is_active(client, completed_backup):
    assert client.post(f"/api/v1/backups/{completed_backup.backup_id}/verify").status_code == 202
    second = client.post(f"/api/v1/backups/{completed_backup.backup_id}/verify")
    assert second.status_code == 409


def test_verifying_an_unknown_backup_is_404(client, registered_application):
    assert client.post("/api/v1/backups/BK-9999/verify").status_code == 404


def test_verification_history_is_listed_for_a_backup(client, completed_backup):
    client.post(f"/api/v1/backups/{completed_backup.backup_id}/verify")
    response = client.get(f"/api/v1/backups/{completed_backup.backup_id}/verifications")
    assert response.status_code == 200
    runs = response.json()
    assert len(runs) == 1
    assert runs[0]["backup_id"] == completed_backup.backup_id


def test_verification_list_includes_the_application_name(client, completed_backup):
    client.post(f"/api/v1/backups/{completed_backup.backup_id}/verify")
    body = client.get("/api/v1/verifications").json()
    assert body[0]["application_name"] == "Invoice Management"


def test_verification_list_rejects_an_unknown_status_filter(client):
    response = client.get("/api/v1/verifications", params={"status": "BANANAS"})
    assert response.status_code == 400


def test_unknown_verification_is_404(client):
    assert client.get("/api/v1/verifications/VR-9999").status_code == 404
    assert client.get("/api/v1/verifications/VR-9999/report").status_code == 404
    assert client.get("/api/v1/verifications/VR-9999/checks").status_code == 404


def test_statistics_report_untested_backups_honestly(client, completed_backup):
    body = client.get("/api/v1/verifications/statistics").json()
    assert body["backups_total"] == 1
    assert body["backups_by_readiness"] == {"UNTESTED": 1}
    assert body["verified_share"] == 0.0
    assert body["untested_count"] == 1


def test_report_separates_lab_failure_from_backup_failure(client, completed_backup):
    """An ERROR must read as 'not tested', not as 'bad backup'."""
    client.post(f"/api/v1/backups/{completed_backup.backup_id}/verify")
    session = SessionLocal()
    try:
        run = session.query(VerificationRun).one()
        run.status = "ERROR"
        run.failure_category = "INFRA_RECOVERY_DATABASE_UNAVAILABLE"
        run.failure_summary = "recovery postgres is down"
        session.commit()
        verification_id = run.verification_id
    finally:
        session.close()

    report = client.get(f"/api/v1/verifications/{verification_id}/report").json()
    assert report["infrastructure_failure"] is True
    assert "was not tested" in report["verdict_explanation"]
    assert "not evidence that the backup is unrecoverable" in report["verdict_explanation"]


def test_report_states_a_real_failure_plainly(client, completed_backup):
    client.post(f"/api/v1/backups/{completed_backup.backup_id}/verify")
    session = SessionLocal()
    try:
        run = session.query(VerificationRun).one()
        run.status = "FAILED"
        run.failure_category = "MISSING_REFERENCED_OBJECT"
        run.failure_summary = "3 invoices reference a file that was not restored."
        run.checks_failed = 1
        session.commit()
        verification_id = run.verification_id
    finally:
        session.close()

    report = client.get(f"/api/v1/verifications/{verification_id}/report").json()
    assert report["infrastructure_failure"] is False
    assert "finding about the backup" in report["verdict_explanation"]


def test_environment_endpoint_reports_an_unreachable_worker(client, monkeypatch):
    def unavailable():
        raise verifier_client.VerifierUnavailableError("connection refused")

    monkeypatch.setattr(verifier_client, "readiness", unavailable)
    body = client.get("/api/v1/verifications/environment").json()
    assert body["available"] is False
    assert "says nothing about the backups themselves" in body["detail"]


def test_environment_endpoint_reports_a_ready_lab(client, monkeypatch):
    monkeypatch.setattr(
        verifier_client,
        "readiness",
        lambda: {
            "ready": True,
            "recovery_database": "reachable",
            "recovery_storage": "reachable",
            "active_runs": 0,
            "capacity_available": True,
        },
    )
    body = client.get("/api/v1/verifications/environment").json()
    assert body["available"] is True
    assert body["recovery_database"] == "reachable"


def test_backup_response_exposes_latest_verification_fields(client, completed_backup):
    body = client.get(f"/api/v1/backups/{completed_backup.backup_id}").json()
    assert body["verification_status"] == "UNTESTED"
    assert body["last_verification_id"] is None
    assert body["last_verified_at"] is None
    assert body["verification_count"] == 0


def test_no_credentials_appear_in_any_verification_response(client, completed_backup):
    client.post(f"/api/v1/backups/{completed_backup.backup_id}/verify")
    for path in (
        "/api/v1/verifications",
        "/api/v1/verifications/statistics",
        f"/api/v1/backups/{completed_backup.backup_id}/verifications",
    ):
        text = client.get(path).text.lower()
        for secret in ("password", "secret_key", "access_key", "pgpassword"):
            assert secret not in text
