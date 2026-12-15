"""Resource ownership and log sanitisation tests for the research runner.

Fault injection only ever runs against resources the runner owns. These
tests pin the checks that enforce that, and the credential isolation that
makes a mistake survivable.
"""
from __future__ import annotations

import pytest

from research import safety, settings as runner_settings

OWNED = runner_settings.ResearchResources(
    database="researchdb",
    bucket="research-invoices",
    application_id="research-workload",
)


@pytest.fixture(autouse=True)
def owned(monkeypatch):
    monkeypatch.setattr(safety, "owned_resources", lambda: OWNED)
    return OWNED


# ---------------------------------------------------------------------------
# Buckets
# ---------------------------------------------------------------------------


def test_the_owned_research_bucket_is_accepted():
    assert safety.assert_research_bucket("research-invoices") == "research-invoices"


@pytest.mark.parametrize(
    "bucket",
    [
        "company-invoices",
        "recoverability-backups",
        "invoicedb",
        "research-other",
        "researchinvoices",
        "my-research-invoices",
        "",
        "../research-invoices",
    ],
)
def test_any_other_bucket_is_refused(bucket):
    with pytest.raises(safety.OwnershipError):
        safety.assert_research_bucket(bucket)


def test_a_production_bucket_is_refused_even_if_it_were_configured(monkeypatch):
    # The blocklist is a backstop behind the positive check: even a
    # misconfiguration naming the company bucket cannot get through.
    monkeypatch.setattr(
        safety,
        "owned_resources",
        lambda: runner_settings.ResearchResources(
            database="researchdb",
            bucket="company-invoices",
            application_id="research-workload",
        ),
    )

    with pytest.raises(safety.OwnershipError):
        safety.assert_research_bucket("company-invoices")


# ---------------------------------------------------------------------------
# Databases
# ---------------------------------------------------------------------------


def test_the_owned_research_database_is_accepted():
    assert safety.assert_research_database("researchdb") == "researchdb"


@pytest.mark.parametrize(
    "database", ["invoicedb", "postgres", "control_plane", "recoverydb", "research db", ""]
)
def test_any_other_database_is_refused(database):
    with pytest.raises(safety.OwnershipError):
        safety.assert_research_database(database)


def test_the_production_database_is_refused_even_if_configured(monkeypatch):
    monkeypatch.setattr(
        safety,
        "owned_resources",
        lambda: runner_settings.ResearchResources(
            database="invoicedb", bucket="research-invoices", application_id="research-workload"
        ),
    )

    with pytest.raises(safety.OwnershipError):
        safety.assert_research_database("invoicedb")


# ---------------------------------------------------------------------------
# Applications
# ---------------------------------------------------------------------------


def test_the_owned_research_application_is_accepted():
    assert safety.assert_research_application("research-workload") == "research-workload"


@pytest.mark.parametrize(
    "application_id", ["invoice-management", "research-other", "workload", ""]
)
def test_fault_injection_cannot_target_a_protected_application(application_id):
    with pytest.raises(safety.OwnershipError):
        safety.assert_research_application(application_id)


# ---------------------------------------------------------------------------
# Object keys
# ---------------------------------------------------------------------------


def test_a_research_invoice_key_is_accepted():
    assert safety.assert_research_object_key("invoices/INV-2026-0001.pdf")


@pytest.mark.parametrize(
    "key",
    [
        "../invoices/x.pdf",
        "invoices/../../etc/passwd",
        "invoices/sub/dir.pdf",
        "manifest.json",
        "/invoices/x.pdf",
        "",
        "invoices/",
    ],
)
def test_a_key_outside_the_invoice_namespace_is_refused(key):
    with pytest.raises(safety.OwnershipError):
        safety.assert_research_object_key(key)


# ---------------------------------------------------------------------------
# Log sanitisation
# ---------------------------------------------------------------------------


def test_configured_secrets_are_redacted(monkeypatch):
    monkeypatch.setattr(safety, "collect_secrets", lambda: ["sup3r-s3cret", "tok-abc"])

    cleaned = safety.sanitize("connecting with sup3r-s3cret and tok-abc")

    assert "sup3r-s3cret" not in cleaned
    assert "tok-abc" not in cleaned
    assert cleaned.count("[REDACTED]") == 2


def test_credentials_inside_a_url_are_redacted():
    cleaned = safety.sanitize(
        "postgresql+psycopg2://research_app:hunter2@research-postgres:5432/researchdb"
    )

    assert "hunter2" not in cleaned
    assert "[REDACTED]" in cleaned
    assert "researchdb" in cleaned


@pytest.mark.parametrize(
    "message",
    [
        "password=hunter2",
        "secret: abcdef",
        "token=ghijkl",
        "access_key=AKIAEXAMPLE",
        "ACCESS-KEY: AKIAEXAMPLE",
    ],
)
def test_credential_shaped_text_is_redacted(message):
    cleaned = safety.sanitize(message)

    assert "[REDACTED]" in cleaned
    assert "hunter2" not in cleaned
    assert "AKIAEXAMPLE" not in cleaned


def test_sanitised_messages_are_length_bounded():
    assert len(safety.sanitize("x" * 10_000)) <= 2000


# ---------------------------------------------------------------------------
# Credential isolation
# ---------------------------------------------------------------------------


def test_the_runner_has_no_production_credential_settings():
    fields = set(runner_settings.RunnerSettings.model_fields)

    # No demo database, no production bucket, no backup repository. The
    # runner reaches production data only through the control plane API,
    # exactly as the Phase 3 verifier does.
    forbidden = [
        name
        for name in fields
        if any(
            token in name
            for token in ("demo_", "postgres_password_demo", "repository_", "backup_s3_")
        )
    ]
    assert forbidden == []
    assert "research_postgres_db" in fields
    assert "research_s3_bucket" in fields


def test_owned_resources_follow_the_configuration():
    resources = runner_settings.owned_resources()

    assert resources.database == runner_settings.get_settings().research_postgres_db
    assert resources.bucket == runner_settings.get_settings().research_s3_bucket


def test_collected_secrets_never_include_an_empty_string():
    assert "" not in runner_settings.collect_secrets()
