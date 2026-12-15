"""Shared fixtures. Nothing here requires Docker or a running service."""
from __future__ import annotations

import pytest

from app.config import get_settings


@pytest.fixture(autouse=True)
def verifier_settings(monkeypatch, tmp_path):
    """Point the worker at a temporary workspace with known fake credentials.

    Settings are patched on the *instance*: pydantic stores values as instance
    attributes, so patching the class would be silently shadowed and the test
    would quietly exercise the real configuration.
    """
    settings = get_settings()
    monkeypatch.setattr(settings, "verifier_work_dir", str(tmp_path))
    monkeypatch.setattr(settings, "verifier_internal_token", "test-token")
    monkeypatch.setattr(settings, "recovery_admin_password", "admin-pw")
    monkeypatch.setattr(settings, "recovery_restore_password", "restore-pw")
    monkeypatch.setattr(settings, "recovery_app_password", "app-pw")
    monkeypatch.setattr(settings, "verifier_s3_access_key", "verifier-key")
    monkeypatch.setattr(settings, "verifier_s3_secret_key", "verifier-secret")
    monkeypatch.setattr(settings, "recovery_s3_access_key", "recovery-key")
    monkeypatch.setattr(settings, "recovery_s3_secret_key", "recovery-secret")
    monkeypatch.setattr(settings, "backup_repository_bucket", "recoverability-backups")
    # Guard: if this fixture ever stops taking effect, fail loudly here
    # rather than quietly writing into a real directory.
    assert get_settings().verifier_work_dir == str(tmp_path)
    return settings


@pytest.fixture
def sample_manifest() -> dict:
    """A manifest in exactly the shape Phase 2's writer produces."""
    return {
        "manifest_version": 1,
        "backup_id": "BK-0001",
        "application_id": "APP-0001",
        "application_name": "Northwind Invoicing",
        "backup_type": "FULL",
        "trigger_type": "MANUAL",
        "consistency_mode": "COORDINATED_WRITE_PAUSE",
        "backup_method": "pg_dump",
        "started_at": "2026-01-01T00:00:00Z",
        "completed_at": "2026-01-01T00:01:00Z",
        "duration_seconds": 60.0,
        "repository": {
            "bucket": "recoverability-backups",
            "prefix": "APP-0001/BK-0001",
        },
        "database": {
            "type": "postgresql",
            "archive": "database.dump",
            "format": "postgresql-custom",
            "size_bytes": 1024,
            "sha256": "a" * 64,
            "server_version": "PostgreSQL 16.6",
        },
        "objects": [
            {
                "source_key": "invoices/INV-001.pdf",
                "backup_key": "objects/invoices/INV-001.pdf",
                "size_bytes": 2048,
                "content_type": "application/pdf",
                "sha256": "b" * 64,
            }
        ],
        "application": {"criticality": "HIGH", "schema_version": "1"},
        "statistics": {
            "file_count": 1,
            "object_storage_size_bytes": 2048,
            "database_size_bytes": 1024,
            "total_size_bytes": 3072,
            "warning_count": 0,
        },
        "warnings": [],
        "verification_status": "UNTESTED",
        "notes": "test fixture",
    }


@pytest.fixture
def sample_checksums(sample_manifest) -> dict:
    return {
        "algorithm": "sha256",
        "database": {
            "path": "database.dump",
            "sha256": sample_manifest["database"]["sha256"],
            "size_bytes": 1024,
        },
        "objects": {
            "invoices/INV-001.pdf": {"sha256": "b" * 64, "size_bytes": 2048},
        },
    }
