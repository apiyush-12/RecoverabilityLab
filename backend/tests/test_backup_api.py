"""Phase 2 API surface: validation, status codes, filtering, statistics."""
from __future__ import annotations

from app.db.session import SessionLocal
from app.models import Backup
from app.models.enums import BACKUP_COMPLETED, BACKUP_FAILED
from app.services import backups as backup_service

APP_ID = "invoice-management"


def _seed_backup(session, backup_id, status, size=1000, files=3):
    from datetime import datetime, timezone

    now = datetime.now(timezone.utc)
    backup = Backup(
        backup_id=backup_id,
        application_id=APP_ID,
        backup_type="FULL",
        trigger_type="MANUAL",
        status=status,
        verification_status="UNTESTED",
        consistency_mode="COORDINATED_WRITE_PAUSE",
        backup_method="pg_dump_custom_format",
        repository_bucket="recoverability-backups",
        repository_prefix=f"applications/{APP_ID}/{backup_id}",
        database_type="postgresql",
        application_criticality="high",
        total_size_bytes=size,
        file_count=files,
        created_at=now,
        completed_at=now if status in (BACKUP_COMPLETED, BACKUP_FAILED) else None,
    )
    session.add(backup)
    session.commit()
    return backup


# ---------------------------------------------------------------------------
# Creating a backup
# ---------------------------------------------------------------------------


def test_create_backup_returns_202_with_identifiers(client, registered_application) -> None:
    response = client.post(f"/api/v1/applications/{APP_ID}/backups")
    assert response.status_code == 202, response.text
    body = response.json()
    assert body["backup_id"].startswith("BK-")
    assert body["job_id"].startswith("JOB-")
    assert body["status"] == "QUEUED"
    assert body["trigger_type"] == "MANUAL"
    assert body["job_id"] in body["message"]


def test_create_backup_does_not_block_on_the_capture(client, registered_application) -> None:
    """The request returns while the backup is still QUEUED."""
    body = client.post(f"/api/v1/applications/{APP_ID}/backups").json()
    detail = client.get(f"/api/v1/backups/{body['backup_id']}").json()
    assert detail["status"] == "QUEUED"
    assert detail["completed_at"] is None


def test_overlapping_backup_request_returns_409(client, registered_application) -> None:
    assert client.post(f"/api/v1/applications/{APP_ID}/backups").status_code == 202
    conflict = client.post(f"/api/v1/applications/{APP_ID}/backups")
    assert conflict.status_code == 409
    assert "already queued or running" in conflict.json()["detail"]


def test_backup_for_unknown_application_is_404(client) -> None:
    assert client.post("/api/v1/applications/nope/backups").status_code == 404


def test_new_backup_is_untested(client, registered_application) -> None:
    body = client.post(f"/api/v1/applications/{APP_ID}/backups").json()
    assert client.get(f"/api/v1/backups/{body['backup_id']}").json()["verification_status"] == "UNTESTED"


# ---------------------------------------------------------------------------
# Inventory and filtering
# ---------------------------------------------------------------------------


def test_list_backups_includes_the_application_name(client, registered_application) -> None:
    client.post(f"/api/v1/applications/{APP_ID}/backups")
    items = client.get("/api/v1/backups").json()
    assert len(items) == 1
    assert items[0]["application_name"] == "Invoice Management"


def test_filter_by_application(client, registered_application) -> None:
    client.post(f"/api/v1/applications/{APP_ID}/backups")
    assert len(client.get(f"/api/v1/backups?application_id={APP_ID}").json()) == 1
    assert client.get("/api/v1/backups?application_id=other").json() == []


def test_filter_by_status(client, registered_application) -> None:
    session = SessionLocal()
    try:
        _seed_backup(session, "BK-8001", BACKUP_COMPLETED)
        _seed_backup(session, "BK-8002", BACKUP_FAILED)
    finally:
        session.close()
    assert len(client.get("/api/v1/backups?status=COMPLETED").json()) == 1
    assert len(client.get("/api/v1/backups?status=FAILED").json()) == 1
    assert len(client.get("/api/v1/backups").json()) == 2


def test_invalid_status_filter_is_rejected(client) -> None:
    assert client.get("/api/v1/backups?status=BANANA").status_code == 422


def test_unknown_backup_is_404(client) -> None:
    assert client.get("/api/v1/backups/BK-404").status_code == 404
    assert client.get("/api/v1/backups/BK-404/manifest").status_code == 404
    assert client.get("/api/v1/backups/BK-404/logs").status_code == 404


def test_manifest_of_an_incomplete_backup_is_404(client, registered_application) -> None:
    body = client.post(f"/api/v1/applications/{APP_ID}/backups").json()
    response = client.get(f"/api/v1/backups/{body['backup_id']}/manifest")
    assert response.status_code == 404
    assert "not a complete recovery point" in response.json()["detail"]


# ---------------------------------------------------------------------------
# Statistics
# ---------------------------------------------------------------------------


def test_statistics_reflect_real_records(client, registered_application) -> None:
    session = SessionLocal()
    try:
        _seed_backup(session, "BK-7001", BACKUP_COMPLETED, size=1000)
        _seed_backup(session, "BK-7002", BACKUP_COMPLETED, size=2500)
        _seed_backup(session, "BK-7003", BACKUP_FAILED, size=0)
    finally:
        session.close()

    stats = client.get("/api/v1/backups/statistics").json()
    assert stats["total_backups"] == 3
    assert stats["completed_backups"] == 2
    assert stats["failed_backups"] == 1
    assert stats["total_backup_size_bytes"] == 3500
    assert stats["latest_backup_id"] in ("BK-7001", "BK-7002")


def test_statistics_report_nothing_verified_yet(client, registered_application) -> None:
    session = SessionLocal()
    try:
        _seed_backup(session, "BK-7101", BACKUP_COMPLETED)
    finally:
        session.close()
    stats = client.get("/api/v1/backups/statistics").json()
    assert stats["verified_backups"] == 0
    assert stats["untested_backups"] == 1


def test_statistics_on_an_empty_system(client) -> None:
    stats = client.get("/api/v1/backups/statistics").json()
    assert stats["total_backups"] == 0
    assert stats["latest_backup_at"] is None
    assert stats["total_backup_size_bytes"] == 0


# ---------------------------------------------------------------------------
# Jobs
# ---------------------------------------------------------------------------


def test_job_is_listed_and_fetchable(client, registered_application) -> None:
    body = client.post(f"/api/v1/applications/{APP_ID}/backups").json()
    jobs = client.get("/api/v1/jobs").json()
    assert [job["job_id"] for job in jobs] == [body["job_id"]]

    detail = client.get(f"/api/v1/jobs/{body['job_id']}").json()
    assert detail["state"] == "QUEUED"
    assert detail["backup_id"] == body["backup_id"]
    assert detail["logs"], "the queue event should be logged"


def test_job_logs_endpoint(client, registered_application) -> None:
    body = client.post(f"/api/v1/applications/{APP_ID}/backups").json()
    logs = client.get(f"/api/v1/jobs/{body['job_id']}/logs").json()
    assert logs and logs[0]["stage"] == "QUEUED"
    assert logs[0]["severity"] == "INFO"


def test_backup_logs_endpoint_matches_job_logs(client, registered_application) -> None:
    body = client.post(f"/api/v1/applications/{APP_ID}/backups").json()
    backup_logs = client.get(f"/api/v1/backups/{body['backup_id']}/logs").json()
    assert backup_logs and backup_logs[0]["backup_id"] == body["backup_id"]


def test_job_filters(client, registered_application) -> None:
    client.post(f"/api/v1/applications/{APP_ID}/backups")
    assert len(client.get(f"/api/v1/jobs?application_id={APP_ID}").json()) == 1
    assert len(client.get("/api/v1/jobs?state=QUEUED").json()) == 1
    assert client.get("/api/v1/jobs?state=SUCCEEDED").json() == []


def test_invalid_job_state_filter_is_rejected(client) -> None:
    assert client.get("/api/v1/jobs?state=NOPE").status_code == 422


def test_unknown_job_is_404(client) -> None:
    assert client.get("/api/v1/jobs/JOB-404").status_code == 404
    assert client.get("/api/v1/jobs/JOB-404/logs").status_code == 404


# ---------------------------------------------------------------------------
# Phase 1 behaviour must be preserved
# ---------------------------------------------------------------------------


def test_phase1_endpoints_still_work(client, registered_application) -> None:
    assert client.get("/api/v1/health").status_code == 200
    assert client.get("/api/v1/applications").status_code == 200
    assert client.get(f"/api/v1/applications/{APP_ID}").status_code == 200
    assert client.get("/api/v1/applications/connection-options").status_code == 200


def test_application_without_backups_can_still_be_deleted(client, registered_application) -> None:
    assert client.delete(f"/api/v1/applications/{APP_ID}").status_code == 204


def test_deleting_an_application_with_backups_is_refused(client, registered_application) -> None:
    """Dropping the registration would drop its backup inventory with it."""
    client.post(f"/api/v1/applications/{APP_ID}/backups")
    response = client.delete(f"/api/v1/applications/{APP_ID}")
    assert response.status_code == 409
    assert "backup record" in response.json()["detail"]
    # The registration survives the refusal.
    assert client.get(f"/api/v1/applications/{APP_ID}").status_code == 200


def test_backup_responses_contain_no_credentials(client, registered_application) -> None:
    from app.config import get_settings

    settings = get_settings()
    client.post(f"/api/v1/applications/{APP_ID}/backups")
    text = (
        client.get("/api/v1/backups").text
        + client.get("/api/v1/jobs").text
        + client.get("/api/v1/backups/statistics").text
    )
    for secret in (
        settings.demo_postgres_password,
        settings.demo_s3_secret_key,
        settings.backup_s3_secret_key,
        settings.backup_s3_access_key,
        settings.demo_app_internal_token or "\x00unlikely",
    ):
        assert secret not in text
