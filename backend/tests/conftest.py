"""Pytest fixtures for control plane tests.

The API tests run against a temporary SQLite control plane database and do not
require Docker. Tests that need live PostgreSQL / object storage are marked
``integration`` and skip automatically when those services are unreachable.
"""
from __future__ import annotations

import os
import tempfile
from collections.abc import Iterator
from contextlib import asynccontextmanager

import pytest

_TMP_DIR = tempfile.mkdtemp(prefix="rlab-tests-")
os.environ.setdefault(
    "CONTROL_PLANE_DATABASE_URL", f"sqlite:///{_TMP_DIR}/control_plane_test.db"
)
# Model artifacts go to a throwaway directory. The registry only ever loads
# from ML_MODELS_DIR, so pointing it at a temporary path also keeps the test
# suite from touching any real model.
os.environ.setdefault("ML_MODELS_DIR", f"{_TMP_DIR}/models")

from fastapi.testclient import TestClient  # noqa: E402

from sqlalchemy.orm import Session  # noqa: E402

from app.db.session import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402
from app.models import (  # noqa: E402
    Application,
    Backup,
    BackupPolicy,
    Base,
    DatasetVersion,
    FeatureSnapshot,
    Job,
    JobLog,
    MLModel,
    MLPrediction,
    ResearchRun,
    ResearchScenario,
    VerificationCheck,
    VerificationPlan,
    VerificationPlanItem,
    VerificationPolicy,
    VerificationRun,
)


@pytest.fixture(scope="session", autouse=True)
def _create_schema() -> Iterator[None]:
    Base.metadata.create_all(bind=engine)
    yield
    Base.metadata.drop_all(bind=engine)


@pytest.fixture(autouse=True)
def _clean_tables() -> Iterator[None]:
    yield
    session = SessionLocal()
    try:
        # Child rows first: foreign keys are enforced.
        for model in (
            VerificationPlanItem,
            VerificationPlan,
            VerificationPolicy,
            MLPrediction,
            MLModel,
            FeatureSnapshot,
            DatasetVersion,
            ResearchScenario,
            ResearchRun,
            JobLog,
            Job,
            VerificationCheck,
            VerificationRun,
            Backup,
            BackupPolicy,
            Application,
        ):
            session.query(model).delete()
        session.commit()
    finally:
        session.close()


@pytest.fixture()
def client() -> Iterator[TestClient]:
    """A TestClient that does NOT start the background worker.

    The worker and scheduler would otherwise pick up queued jobs mid-test and
    attempt real pg_dump and S3 calls. Tests drive the orchestrator directly
    instead.
    """
    app.router.lifespan_context = _null_lifespan
    with TestClient(app) as test_client:
        yield test_client


@asynccontextmanager
async def _null_lifespan(_app):
    yield


@pytest.fixture()
def db_session() -> Iterator[Session]:
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture()
def registered_application(client, registration_payload):
    """An application registered through the real API."""
    response = client.post("/api/v1/applications", json=registration_payload)
    assert response.status_code == 201, response.text
    session = SessionLocal()
    try:
        yield session.get(Application, registration_payload["application_id"])
    finally:
        session.close()


@pytest.fixture()
def registration_payload() -> dict[str, str]:
    return {
        "application_id": "invoice-management",
        "name": "Invoice Management",
        "description": "Demo company invoice workload",
        "environment": "development",
        "criticality": "high",
        "database_type": "postgresql",
        "database_connection_ref": "demo_postgres",
        "storage_type": "s3_compatible",
        "storage_connection_ref": "demo_s3",
        "storage_bucket": "company-invoices",
        "health_check_ref": "demo_app_health",
    }


@pytest.fixture()
def completed_backup(registered_application) -> Backup:
    """A COMPLETED backup record: the only kind that can be verified."""
    from datetime import datetime, timezone

    session = SessionLocal()
    try:
        backup = Backup(
            backup_id="BK-0001",
            application_id=registered_application.application_id,
            backup_type="FULL",
            trigger_type="MANUAL",
            status="COMPLETED",
            verification_status="UNTESTED",
            consistency_mode="COORDINATED_WRITE_PAUSE",
            backup_method="pg_dump",
            repository_bucket="recoverability-backups",
            repository_prefix=f"{registered_application.application_id}/BK-0001",
            manifest_location=(
                f"s3://recoverability-backups/"
                f"{registered_application.application_id}/BK-0001/manifest.json"
            ),
            database_size_bytes=1024,
            database_sha256="a" * 64,
            object_storage_size_bytes=2048,
            total_size_bytes=3072,
            file_count=20,
            warning_count=0,
            database_type="postgresql",
            application_criticality="high",
            started_at=datetime.now(timezone.utc),
            completed_at=datetime.now(timezone.utc),
            duration_seconds=12.5,
        )
        session.add(backup)
        session.commit()
        session.refresh(backup)
        session.expunge(backup)
        return backup
    finally:
        session.close()


@pytest.fixture()
def failed_backup(registered_application) -> Backup:
    """A FAILED backup: there is no complete package to restore."""
    session = SessionLocal()
    try:
        backup = Backup(
            backup_id="BK-0002",
            application_id=registered_application.application_id,
            backup_type="FULL",
            trigger_type="MANUAL",
            status="FAILED",
            verification_status="UNTESTED",
            consistency_mode="COORDINATED_WRITE_PAUSE",
            backup_method="pg_dump",
            repository_bucket="recoverability-backups",
            repository_prefix=f"{registered_application.application_id}/BK-0002",
            database_type="postgresql",
            application_criticality="high",
            error_message="pg_dump exited 1",
        )
        session.add(backup)
        session.commit()
        session.refresh(backup)
        session.expunge(backup)
        return backup
    finally:
        session.close()


@pytest.fixture()
def fixture_dataset_dir(tmp_path):
    """A complete test-only dataset export on disk.

    Explicitly a fixture: loaded with ``is_research_data=False``, so any
    model fitted on it is registered as FIXTURE and can never be activated.
    """
    from tests.ml_helpers import build_fixture_dataset

    return build_fixture_dataset(tmp_path / "dataset-v1")


@pytest.fixture()
def fixture_dataset(fixture_dataset_dir):
    from tests.ml_helpers import load_fixture

    return load_fixture(fixture_dataset_dir)


@pytest.fixture(autouse=True)
def _clear_model_cache() -> Iterator[None]:
    """Never let one test's loaded model answer another test's prediction."""
    from app.ml import registry

    registry.clear_cache()
    yield
    registry.clear_cache()


@pytest.fixture(autouse=True)
def _clear_model_artifacts() -> Iterator[None]:
    """Empty the models directory between tests.

    Model rows are deleted from the database after every test, so leaving
    the artifacts behind would make a later save collide with a directory
    whose owning record no longer exists.
    """
    import shutil

    from app.ml.config import models_root

    yield
    root = models_root()
    if root.is_dir():
        shutil.rmtree(root, ignore_errors=True)
