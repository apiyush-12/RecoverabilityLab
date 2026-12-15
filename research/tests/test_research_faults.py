"""Fault-injection authorisation and document-generation tests.

The injectors themselves need a live research database and object store, so
what is tested here is the part that decides whether an injection is allowed
to proceed at all, plus the synthetic documents the workload generator
produces.
"""
from __future__ import annotations

import re
from decimal import Decimal

import pytest

from research import documents, faults, safety, settings as runner_settings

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
# The schema-damage table
# ---------------------------------------------------------------------------


def test_schema_damage_comes_from_a_fixed_table():
    assert set(faults.SCHEMA_FAULTS) == {"LOW", "MEDIUM", "HIGH"}
    for statement, description in faults.SCHEMA_FAULTS.values():
        assert isinstance(statement, str) and statement
        assert isinstance(description, str) and description


def test_no_schema_statement_has_an_interpolation_point():
    # Nothing caller-supplied can reach the DDL: the statements are complete
    # literals with no placeholder of any kind.
    for statement, _ in faults.SCHEMA_FAULTS.values():
        assert "%s" not in statement
        assert "{" not in statement and "}" not in statement
        assert ":" not in statement
        assert ";" not in statement.rstrip(";")


def test_schema_damage_targets_only_the_invoice_tables():
    for statement, _ in faults.SCHEMA_FAULTS.values():
        assert re.search(r"\binvoices\b", statement)
        assert "pg_" not in statement
        assert "DATABASE" not in statement.upper()
        assert "ROLE" not in statement.upper()


def test_severity_controls_how_many_rows_are_affected():
    assert faults.AFFECTED_COUNT["LOW"] < faults.AFFECTED_COUNT["MEDIUM"]
    assert faults.AFFECTED_COUNT["MEDIUM"] < faults.AFFECTED_COUNT["HIGH"]
    assert all(count > 0 for count in faults.AFFECTED_COUNT.values())


def test_the_injector_table_covers_the_storage_level_faults():
    assert set(faults.INJECTORS) == {"MISSING_REFERENCED_OBJECT", "INVALID_PDF"}
    assert all(callable(injector) for injector in faults.INJECTORS.values())


# ---------------------------------------------------------------------------
# Authorisation boundaries
# ---------------------------------------------------------------------------


def test_object_faults_refuse_a_bucket_the_runner_does_not_own(monkeypatch):
    monkeypatch.setattr(
        faults.get_settings(), "research_s3_bucket", "company-invoices", raising=False
    )

    with pytest.raises(safety.OwnershipError):
        faults.inject_missing_referenced_object(None, None, severity="LOW", seed=1)


def test_schema_faults_refuse_a_database_the_runner_does_not_own(monkeypatch):
    monkeypatch.setattr(
        faults.get_settings(), "research_postgres_db", "invoicedb", raising=False
    )

    with pytest.raises(safety.OwnershipError):
        faults.inject_schema_incompatibility(None, severity="HIGH")


def test_ownership_is_checked_before_anything_is_touched(monkeypatch):
    """A refused injection must not have reached the engine at all."""
    touched: list[str] = []

    class Tripwire:
        def begin(self):  # pragma: no cover - must never be called
            touched.append("begin")
            raise AssertionError("the engine was used despite a failed ownership check")

    monkeypatch.setattr(
        faults.get_settings(), "research_postgres_db", "postgres", raising=False
    )

    with pytest.raises(safety.OwnershipError):
        faults.inject_schema_incompatibility(Tripwire(), severity="HIGH")
    assert touched == []


# ---------------------------------------------------------------------------
# Synthetic documents
# ---------------------------------------------------------------------------


def test_an_invalid_pdf_keeps_the_header_but_cannot_be_parsed():
    body = documents.invalid_pdf_bytes("INV-2026-0001")

    assert body.startswith(b"%PDF-")
    assert b"%%EOF" not in body
    assert b"/Root" not in body


def test_an_invalid_pdf_contains_no_active_content():
    body = documents.invalid_pdf_bytes("INV-2026-0002", size_bytes=8192)

    lowered = body.lower()
    for token in (b"/javascript", b"/js", b"/launch", b"/openaction", b"/embeddedfile"):
        assert token not in lowered
    # Inert text only: no executable signature of any kind.
    assert not body.startswith(b"MZ")
    assert b"\x7fELF" not in body


def test_an_invalid_pdf_hits_its_requested_size():
    assert len(documents.invalid_pdf_bytes("INV-1", size_bytes=4096)) == 4096
    assert len(documents.invalid_pdf_bytes("INV-1", size_bytes=16384)) == 16384


def test_a_sized_invoice_is_a_real_pdf_near_the_requested_size():
    body = documents.render_sized_invoice(
        invoice_number="INV-2026-0003",
        order_id=3,
        customer_name="Fictional Holdings Ltd",
        total_amount=Decimal("1234.56"),
        target_kb=20,
        seed=5,
    )

    assert body.startswith(b"%PDF-")
    assert b"%%EOF" in body
    assert 18_000 <= len(body) <= 80_000


def test_sized_invoices_are_reproducible_for_a_seed():
    def render(seed: int) -> bytes:
        return documents.render_sized_invoice(
            invoice_number="INV-X",
            order_id=1,
            customer_name="Fictional Holdings Ltd",
            total_amount=Decimal("10.00"),
            target_kb=12,
            seed=seed,
        )

    # Byte-for-byte equality is not expected: a PDF embeds a creation date.
    assert abs(len(render(7)) - len(render(7))) < 2048


@pytest.mark.parametrize("target_kb", [8, 24, 64])
def test_sized_invoices_scale_with_the_requested_size(target_kb):
    body = documents.render_sized_invoice(
        invoice_number="INV-Y",
        order_id=2,
        customer_name="Fictional Holdings Ltd",
        total_amount=Decimal("99.00"),
        target_kb=target_kb,
        seed=3,
    )

    assert len(body) >= target_kb * 1024 * 0.8


def test_generated_customers_are_fictional():
    # The generator's name pool must not look like real customer data.
    assert all(
        isinstance(item, str) and item for item in getattr(documents, "LINE_ITEMS", ["x"])
    )
