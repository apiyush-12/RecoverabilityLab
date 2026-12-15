"""Secret scrubbing and generated-identifier guards."""
from __future__ import annotations

import pytest

from app import safety


def test_sanitize_removes_configured_secrets():
    text = "connecting with password restore-pw and key verifier-secret"
    cleaned = safety.sanitize(text)
    assert "restore-pw" not in cleaned
    assert "verifier-secret" not in cleaned
    assert "***" in cleaned


def test_sanitize_strips_url_credentials():
    cleaned = safety.sanitize("postgresql://someuser:hunter2@recovery-postgres:5432/db")
    assert "hunter2" not in cleaned
    assert "someuser" not in cleaned
    assert "recovery-postgres:5432/db" in cleaned


def test_sanitize_strips_env_style_secrets():
    cleaned = safety.sanitize("PGPASSWORD=supersecret psql ...")
    assert "supersecret" not in cleaned


def test_sanitize_truncates_long_text():
    cleaned = safety.sanitize("x" * 5000, limit=100)
    assert len(cleaned) < 200
    assert "truncated" in cleaned


def test_generated_database_name_matches_pattern():
    token = safety.new_resource_token()
    name = safety.recovery_database_name(token)
    assert safety.RECOVERY_DB_PATTERN.match(name)
    safety.assert_safe_database_name(name)


def test_generated_bucket_name_matches_pattern():
    token = safety.new_resource_token()
    bucket = safety.recovery_bucket_name(token)
    assert safety.RECOVERY_BUCKET_PATTERN.match(bucket)
    # DNS-safe: lowercase, no underscores, within the S3 length limit.
    assert bucket.islower() and "_" not in bucket and len(bucket) <= 63


@pytest.mark.parametrize(
    "name",
    [
        "postgres",
        "invoicedb",
        "rlab_recovery_short",
        'rlab_recovery_00000000000000000000000000000000"; DROP DATABASE postgres; --',
        "",
        "RLAB_RECOVERY_" + "a" * 32,
    ],
)
def test_refuses_database_names_it_did_not_generate(name):
    """The point of the guard: a production name can never be used."""
    with pytest.raises(ValueError):
        safety.assert_safe_database_name(name)


@pytest.mark.parametrize(
    "bucket",
    [
        "company-invoices",
        "recoverability-backups",
        "rlab-recovery-short",
        "",
        "rlab-recovery-" + "a" * 31,
    ],
)
def test_refuses_buckets_it_did_not_generate(bucket):
    with pytest.raises(ValueError):
        safety.assert_safe_recovery_bucket(bucket)


def test_quote_identifier_rejects_embedded_quotes():
    with pytest.raises(ValueError):
        safety.quote_identifier('bad"name')


def test_tokens_are_unique():
    tokens = {safety.new_resource_token() for _ in range(200)}
    assert len(tokens) == 200
