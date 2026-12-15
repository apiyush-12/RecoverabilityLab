"""Feature 6, levels 2 to 4. No PostgreSQL and no object storage required."""
from __future__ import annotations

import io

import pytest
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

from app import validation
from app.object_restore import RestoredObject
from app.results import CheckRecorder
from tests.fakes import FakeConnection, FakeS3

RECOVERY_BUCKET = "rlab-recovery-" + "0" * 32


def _real_pdf(text: str = "INV-001") -> bytes:
    buffer = io.BytesIO()
    doc = canvas.Canvas(buffer, pagesize=A4)
    doc.drawString(100, 700, text)
    doc.showPage()
    doc.save()
    return buffer.getvalue()


def _healthy_connection(**overrides) -> FakeConnection:
    defaults = dict(
        tables={
            "customers": {"id", "name", "email", "created_at"},
            "orders": {"id", "customer_id", "total_amount", "status", "created_at"},
            "invoices": {
                "id",
                "order_id",
                "invoice_number",
                "file_key",
                "file_size_bytes",
                "content_type",
                "created_at",
            },
        },
        foreign_keys={
            ("orders", "customer_id", "customers"),
            ("invoices", "order_id", "orders"),
        },
        row_counts={"customers": 10, "orders": 20, "invoices": 20},
        invoices=[("INV-001", "invoices/INV-001.pdf", 2048)],
    )
    defaults.update(overrides)
    return FakeConnection(**defaults)


# --- Level 2 ---------------------------------------------------------------


def test_valid_pdfs_pass_format_validation():
    recovery = FakeS3()
    pdf = _real_pdf()
    recovery.seed(RECOVERY_BUCKET, "invoices/INV-001.pdf", pdf, "application/pdf")
    recorder = CheckRecorder()

    validation.validate_file_formats(
        recovery_client=recovery,
        bucket=RECOVERY_BUCKET,
        restored_objects=[
            RestoredObject("invoices/INV-001.pdf", "invoices/INV-001.pdf", len(pdf), "x", "application/pdf")
        ],
        recorder=recorder,
    )
    assert not recorder.has_failures()
    assert "1 pages total" in (recorder.checks[0].actual or "")


def test_a_file_that_is_not_a_pdf_fails_format_validation():
    """Byte-identical is not the same as usable."""
    recovery = FakeS3()
    recovery.seed(RECOVERY_BUCKET, "invoices/INV-001.pdf", b"this is not a pdf", "application/pdf")
    recorder = CheckRecorder()

    validation.validate_file_formats(
        recovery_client=recovery,
        bucket=RECOVERY_BUCKET,
        restored_objects=[
            RestoredObject("invoices/INV-001.pdf", "invoices/INV-001.pdf", 17, "x", "application/pdf")
        ],
        recorder=recorder,
    )
    assert recorder.has_failures()
    assert "PDF header" in (recorder.checks[0].detail or "")


def test_truncated_pdf_fails_to_parse():
    recovery = FakeS3()
    pdf = _real_pdf()[:120]
    recovery.seed(RECOVERY_BUCKET, "invoices/INV-001.pdf", pdf, "application/pdf")
    recorder = CheckRecorder()

    validation.validate_file_formats(
        recovery_client=recovery,
        bucket=RECOVERY_BUCKET,
        restored_objects=[
            RestoredObject("invoices/INV-001.pdf", "invoices/INV-001.pdf", len(pdf), "x", "application/pdf")
        ],
        recorder=recorder,
    )
    assert recorder.has_failures()


def test_non_pdf_files_get_an_honest_generic_check():
    recovery = FakeS3()
    recovery.seed(RECOVERY_BUCKET, "data/export.csv", b"a,b,c", "text/csv")
    recorder = CheckRecorder()

    validation.validate_file_formats(
        recovery_client=recovery,
        bucket=RECOVERY_BUCKET,
        restored_objects=[RestoredObject("data/export.csv", "data/export.csv", 5, "x", "text/csv")],
        recorder=recorder,
    )
    names = [c.name for c in recorder.checks]
    assert "Restored PDF documents are readable" in names
    pdf_check = next(c for c in recorder.checks if c.name == "Restored PDF documents are readable")
    assert pdf_check.status == "SKIPPED"
    generic = next(c for c in recorder.checks if "non-PDF" in c.name)
    assert generic.status == "PASSED"
    assert "not validated" in (generic.detail or "")


# --- Level 3 ---------------------------------------------------------------


def test_healthy_database_passes_all_level_three_checks():
    recorder = CheckRecorder()
    snapshot = validation.validate_database(connection=_healthy_connection(), recorder=recorder)
    assert not recorder.has_failures()
    assert snapshot.row_counts == {"customers": 10, "orders": 20, "invoices": 20}
    assert snapshot.total_rows == 50
    assert snapshot.invoice_file_keys == {"INV-001": "invoices/INV-001.pdf"}


def test_missing_table_is_detected():
    connection = _healthy_connection(
        tables={"customers": {"id", "name", "email", "created_at"}},
        row_counts={"customers": 10},
        invoices=[],
    )
    recorder = CheckRecorder()
    validation.validate_database(connection=connection, recorder=recorder)
    schema_check = recorder.checks[0]
    assert schema_check.status == "FAILED"
    assert "orders" in (schema_check.detail or "")


def test_missing_column_is_detected():
    connection = _healthy_connection(
        tables={
            "customers": {"id", "name", "email", "created_at"},
            "orders": {"id", "customer_id", "status", "created_at"},
            "invoices": {
                "id", "order_id", "invoice_number", "file_key",
                "file_size_bytes", "content_type", "created_at",
            },
        }
    )
    recorder = CheckRecorder()
    validation.validate_database(connection=connection, recorder=recorder)
    assert recorder.checks[0].status == "FAILED"
    assert "total_amount" in (recorder.checks[0].detail or "")


def test_dropped_foreign_key_is_detected():
    connection = _healthy_connection(
        foreign_keys={("orders", "customer_id", "customers")}
    )
    recorder = CheckRecorder()
    validation.validate_database(connection=connection, recorder=recorder)
    fk_check = next(c for c in recorder.checks if "Referential integrity" in c.name)
    assert fk_check.status == "FAILED"


def test_orphaned_rows_are_detected():
    connection = _healthy_connection(orphan_invoices=3)
    recorder = CheckRecorder()
    validation.validate_database(connection=connection, recorder=recorder)
    fk_check = next(c for c in recorder.checks if "Referential integrity" in c.name)
    assert fk_check.status == "FAILED"
    assert "3 invoices reference a missing order" in (fk_check.detail or "")


def test_empty_restored_table_is_reported():
    """An empty table after a restore is never passed over silently."""
    connection = _healthy_connection(row_counts={"customers": 10, "orders": 20, "invoices": 0})
    recorder = CheckRecorder()
    validation.validate_database(connection=connection, recorder=recorder)
    count_check = next(c for c in recorder.checks if "contain data" in c.name)
    assert count_check.status == "FAILED"
    assert "invoices" in (count_check.detail or "")


# --- Level 4: the check this project exists for ----------------------------


def test_consistent_database_and_object_store_pass():
    snapshot = validation.DatabaseSnapshot(
        row_counts={"invoices": 2},
        invoice_file_keys={"INV-001": "invoices/INV-001.pdf", "INV-002": "invoices/INV-002.pdf"},
        invoice_sizes={"invoices/INV-001.pdf": 100, "invoices/INV-002.pdf": 200},
    )
    recorder = CheckRecorder()
    ok = validation.validate_cross_service_consistency(
        snapshot=snapshot,
        restored_keys={"invoices/INV-001.pdf", "invoices/INV-002.pdf"},
        restored_sizes={"invoices/INV-001.pdf": 100, "invoices/INV-002.pdf": 200},
        recorder=recorder,
    )
    assert ok
    assert not recorder.has_failures()


def test_invoice_referencing_a_file_that_was_not_backed_up_fails():
    """Levels 1-3 can all pass while the application is still unusable."""
    snapshot = validation.DatabaseSnapshot(
        row_counts={"invoices": 2},
        invoice_file_keys={"INV-001": "invoices/INV-001.pdf", "INV-002": "invoices/INV-002.pdf"},
        invoice_sizes={"invoices/INV-001.pdf": 100},
    )
    recorder = CheckRecorder()
    ok = validation.validate_cross_service_consistency(
        snapshot=snapshot,
        restored_keys={"invoices/INV-001.pdf"},
        restored_sizes={"invoices/INV-001.pdf": 100},
        recorder=recorder,
    )
    assert not ok
    assert recorder.has_failures()
    detail = recorder.checks[0].detail or ""
    assert "INV-002" in detail and "not restored" in detail


def test_size_disagreement_between_database_and_file_is_detected():
    snapshot = validation.DatabaseSnapshot(
        row_counts={"invoices": 1},
        invoice_file_keys={"INV-001": "invoices/INV-001.pdf"},
        invoice_sizes={"invoices/INV-001.pdf": 999},
    )
    recorder = CheckRecorder()
    ok = validation.validate_cross_service_consistency(
        snapshot=snapshot,
        restored_keys={"invoices/INV-001.pdf"},
        restored_sizes={"invoices/INV-001.pdf": 100},
        recorder=recorder,
    )
    assert not ok


def test_unreferenced_restored_files_are_reported_but_do_not_fail():
    """A file nobody points at does not break the application."""
    snapshot = validation.DatabaseSnapshot(
        row_counts={"invoices": 1},
        invoice_file_keys={"INV-001": "invoices/INV-001.pdf"},
        invoice_sizes={"invoices/INV-001.pdf": 100},
    )
    recorder = CheckRecorder()
    ok = validation.validate_cross_service_consistency(
        snapshot=snapshot,
        restored_keys={"invoices/INV-001.pdf", "invoices/ORPHAN.pdf"},
        restored_sizes={"invoices/INV-001.pdf": 100, "invoices/ORPHAN.pdf": 50},
        recorder=recorder,
    )
    assert ok
    assert not recorder.has_failures()
    orphan_check = next(c for c in recorder.checks if "no database reference" in c.name)
    assert orphan_check.status == "PASSED"
    assert "ORPHAN" in (orphan_check.detail or "")
