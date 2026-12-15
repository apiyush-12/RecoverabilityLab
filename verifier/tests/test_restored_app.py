"""Feature 6, level 5: what the restored application is and is not given."""
from __future__ import annotations

import pytest

from app import restored_app
from app.config import get_settings
from app.safety import new_resource_token, recovery_bucket_name, recovery_database_name


@pytest.fixture
def names() -> tuple[str, str]:
    token = new_resource_token()
    return recovery_database_name(token), recovery_bucket_name(token)


def test_environment_points_only_at_the_recovery_stack(names):
    database_name, bucket = names
    env = restored_app.build_environment(database_name=database_name, recovery_bucket=bucket)
    s = get_settings()

    assert env["POSTGRES_HOST"] == s.recovery_postgres_host
    assert env["POSTGRES_DB"] == database_name
    assert env["S3_ENDPOINT_URL"] == s.recovery_s3_endpoint_url
    assert env["S3_BUCKET"] == bucket


def test_restored_application_gets_the_read_only_account(names):
    database_name, bucket = names
    env = restored_app.build_environment(database_name=database_name, recovery_bucket=bucket)
    s = get_settings()

    assert env["POSTGRES_USER"] == s.recovery_app_user
    assert env["POSTGRES_PASSWORD"] == s.recovery_app_password
    # Administrative credentials must never reach the restored process.
    assert env["POSTGRES_USER"] != s.recovery_admin_user
    assert s.recovery_admin_password not in env.values()
    assert s.recovery_restore_password not in env.values()


def test_backup_repository_credentials_are_not_inherited(names, monkeypatch):
    """A minimal environment, so the child cannot read the backup repository."""
    monkeypatch.setenv("VERIFIER_S3_ACCESS_KEY", "verifier-key")
    monkeypatch.setenv("BACKUP_S3_ENDPOINT_URL", "http://seaweedfs:8333")
    database_name, bucket = names
    env = restored_app.build_environment(database_name=database_name, recovery_bucket=bucket)

    assert "VERIFIER_S3_ACCESS_KEY" not in env
    assert "BACKUP_S3_ENDPOINT_URL" not in env
    assert get_settings().verifier_s3_secret_key not in env.values()


def test_seeding_is_disabled_in_the_restored_application(names):
    """Seeding would write fabricated rows into the data under test."""
    database_name, bucket = names
    env = restored_app.build_environment(database_name=database_name, recovery_bucket=bucket)
    assert env["SEED_ON_STARTUP"] == "false"


def test_internal_coordination_token_is_empty(names):
    """Nothing may pause or resume the restored instance."""
    database_name, bucket = names
    env = restored_app.build_environment(database_name=database_name, recovery_bucket=bucket)
    assert env["INTERNAL_API_TOKEN"] == ""


def test_refuses_names_it_did_not_generate():
    with pytest.raises(ValueError):
        restored_app.build_environment(
            database_name="invoicedb", recovery_bucket=recovery_bucket_name(new_resource_token())
        )
    with pytest.raises(ValueError):
        restored_app.build_environment(
            database_name=recovery_database_name(new_resource_token()),
            recovery_bucket="company-invoices",
        )
