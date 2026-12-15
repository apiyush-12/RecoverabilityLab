"""Feature 6: validation levels 2 to 4 against the restored environment.

Level 1 (integrity) lives in :mod:`app.integrity` and runs before anything is
restored. Level 5 (the restored application's own API) lives in
:mod:`app.restored_app`.

Level 4 is the one this project exists for. Levels 1 to 3 can all pass on a
backup that is useless: the archive hashes correctly, the PDFs parse, the
tables and foreign keys are intact -- and yet every invoice row points at a
file that was never captured. Cross-service consistency is what catches that,
because it is the only check that joins the database's view of the world to
the object store's.
"""
from __future__ import annotations

import io
from dataclasses import dataclass
from typing import Any

import psycopg2

from app.results import (
    LEVEL_APPLICATION_CONSISTENCY,
    LEVEL_DATABASE,
    LEVEL_FILE_FORMAT,
    CheckRecorder,
    InfrastructureFailure,
    Stopwatch,
)
from app.safety import sanitize

CHECK_TYPE_FILE_FORMAT = "FILE_FORMAT"
CHECK_TYPE_DATABASE = "DATABASE"
CHECK_TYPE_CONSISTENCY = "APPLICATION_CONSISTENCY"

FAILURE_INFRA_RECOVERY_DATABASE = "INFRA_RECOVERY_DATABASE_UNAVAILABLE"

# The demonstration application's schema. Kept explicit rather than
# introspected from a live production database: verification must not need
# production access, and a *missing* table has to be detectable.
EXPECTED_TABLES = ("customers", "orders", "invoices")
EXPECTED_COLUMNS = {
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
}
EXPECTED_FOREIGN_KEYS = {
    ("orders", "customer_id", "customers"),
    ("invoices", "order_id", "orders"),
}

PDF_MAGIC = b"%PDF-"


@dataclass
class DatabaseSnapshot:
    """What the restored database actually contains."""

    row_counts: dict[str, int]
    invoice_file_keys: dict[str, str]  # invoice_number -> file_key
    invoice_sizes: dict[str, int]  # file_key -> recorded file_size_bytes

    @property
    def total_rows(self) -> int:
        return sum(self.row_counts.values())


# ---------------------------------------------------------------------------
# Level 2: file format validation
# ---------------------------------------------------------------------------


def validate_file_formats(
    *,
    recovery_client,
    bucket: str,
    restored_objects: list,
    recorder: CheckRecorder,
    max_bytes: int = 32 * 1024 * 1024,
) -> None:
    """Confirm restored files are still well-formed documents.

    A byte-identical file is not automatically a *usable* file -- but a file
    whose bytes hash correctly and still fails to parse would mean the
    original was already broken when it was backed up. Both are worth
    knowing, so this is recorded separately from the digest checks.
    """
    timer = Stopwatch()
    pdfs = [o for o in restored_objects if _looks_like_pdf(o)]
    others = [o for o in restored_objects if not _looks_like_pdf(o)]

    problems: list[str] = []
    pages_total = 0
    for item in pdfs:
        if item.size_bytes > max_bytes:
            problems.append(f"{item.source_key}: too large to parse ({item.size_bytes} bytes)")
            continue
        try:
            raw = recovery_client.get_object(Bucket=bucket, Key=item.recovery_key)["Body"].read()
        except Exception as exc:  # noqa: BLE001 - reported as infrastructure
            raise InfrastructureFailure(
                "INFRA_RECOVERY_STORAGE_UNAVAILABLE",
                f"Could not read a restored object for format validation: "
                f"{sanitize(exc, limit=300)}",
            ) from exc

        problem, pages = _validate_pdf_bytes(item.source_key, raw)
        if problem:
            problems.append(problem)
        else:
            pages_total += pages

    if pdfs:
        status_args = {
            "expected": f"{len(pdfs)} PDF files parse and contain at least one page",
            "actual": (
                f"{len(pdfs) - len(problems)} of {len(pdfs)} valid, "
                f"{pages_total} pages total"
            ),
            "items_checked": len(pdfs),
            "items_failed": len(problems),
            "duration_seconds": timer.elapsed(),
        }
        if problems:
            recorder.failed(
                CHECK_TYPE_FILE_FORMAT,
                LEVEL_FILE_FORMAT,
                "Restored PDF documents are readable",
                detail=sanitize("; ".join(problems[:20])),
                **status_args,
            )
        else:
            recorder.passed(
                CHECK_TYPE_FILE_FORMAT,
                LEVEL_FILE_FORMAT,
                "Restored PDF documents are readable",
                **status_args,
            )
    else:
        recorder.skipped(
            CHECK_TYPE_FILE_FORMAT,
            LEVEL_FILE_FORMAT,
            "Restored PDF documents are readable",
            expected="at least one PDF in the backup",
            actual="no PDF files in this backup",
            duration_seconds=timer.elapsed(),
        )

    # Non-PDF files get a generic, honest check: they were restored at a
    # non-zero length. Claiming more than that would be dishonest, since
    # nothing here knows their format.
    if others:
        empty = [o.source_key for o in others if o.size_bytes == 0]
        args = {
            "expected": f"{len(others)} non-PDF files restored with content",
            "actual": f"{len(others) - len(empty)} of {len(others)} non-empty",
            "items_checked": len(others),
            "items_failed": len(empty),
            "detail": (
                "Format is not validated for these types; only that the restored "
                "file is non-empty."
            ),
            "duration_seconds": timer.elapsed(),
        }
        if empty:
            recorder.failed(
                CHECK_TYPE_FILE_FORMAT,
                LEVEL_FILE_FORMAT,
                "Restored non-PDF files are non-empty",
                **args,
            )
        else:
            recorder.passed(
                CHECK_TYPE_FILE_FORMAT,
                LEVEL_FILE_FORMAT,
                "Restored non-PDF files are non-empty",
                **args,
            )


def _looks_like_pdf(item) -> bool:
    if (item.content_type or "").lower() == "application/pdf":
        return True
    return item.source_key.lower().endswith(".pdf")


def _validate_pdf_bytes(name: str, raw: bytes) -> tuple[str | None, int]:
    """Parse a PDF. Returns (problem or None, page count).

    The document is never rendered and no embedded action, script or
    attachment is executed -- only the page structure is read.
    """
    if not raw.startswith(PDF_MAGIC):
        return (f"{name}: does not begin with a PDF header", 0)
    try:
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(raw))
        pages = len(reader.pages)
    except Exception as exc:  # noqa: BLE001 - any parse failure is a finding
        return (f"{name}: PDF could not be parsed ({sanitize(exc, limit=200)})", 0)
    if pages < 1:
        return (f"{name}: PDF contains no pages", 0)
    return (None, pages)


# ---------------------------------------------------------------------------
# Level 3: database validation
# ---------------------------------------------------------------------------


def validate_database(
    *,
    connection,
    recorder: CheckRecorder,
    expected_row_counts: dict[str, int] | None = None,
) -> DatabaseSnapshot:
    """Inspect the restored schema and data. Read-only throughout."""
    _check_schema(connection, recorder)
    _check_foreign_keys(connection, recorder)
    snapshot = _check_row_counts(connection, recorder, expected_row_counts)
    _check_sample_queries(connection, recorder)
    return snapshot


def _query(connection, sql: str, params: tuple = ()) -> list[tuple]:
    try:
        with connection.cursor() as cur:
            cur.execute(sql, params)
            return cur.fetchall()
    except psycopg2.Error as exc:
        raise InfrastructureFailure(
            FAILURE_INFRA_RECOVERY_DATABASE,
            f"A validation query failed against the restored database: "
            f"{sanitize(exc, limit=300)}",
        ) from exc


def _check_schema(connection, recorder: CheckRecorder) -> None:
    timer = Stopwatch()
    rows = _query(
        connection,
        "SELECT table_name, column_name FROM information_schema.columns "
        "WHERE table_schema = 'public'",
    )
    found: dict[str, set[str]] = {}
    for table, column in rows:
        found.setdefault(table, set()).add(column)

    problems: list[str] = []
    for table in EXPECTED_TABLES:
        if table not in found:
            problems.append(f"table '{table}' is missing")
            continue
        missing = EXPECTED_COLUMNS[table] - found[table]
        if missing:
            problems.append(f"table '{table}' is missing columns {sorted(missing)}")

    args = {
        "expected": f"tables {list(EXPECTED_TABLES)} with their expected columns",
        "actual": f"{len(found)} tables restored",
        "items_checked": len(EXPECTED_TABLES),
        "items_failed": len(problems),
        "duration_seconds": timer.elapsed(),
    }
    if problems:
        recorder.failed(
            CHECK_TYPE_DATABASE,
            LEVEL_DATABASE,
            "Restored schema contains the expected tables and columns",
            detail=sanitize("; ".join(problems)),
            **args,
        )
    else:
        recorder.passed(
            CHECK_TYPE_DATABASE,
            LEVEL_DATABASE,
            "Restored schema contains the expected tables and columns",
            **args,
        )


def _check_foreign_keys(connection, recorder: CheckRecorder) -> None:
    """Confirm the declared foreign keys survived, then that no row violates them.

    Both halves matter. A restore that dropped the constraints would leave the
    data looking fine while silently losing the guarantee; a restore that kept
    the constraints but lost parent rows cannot happen in PostgreSQL, but a
    dump restored with constraints disabled could.
    """
    timer = Stopwatch()
    rows = _query(
        connection,
        """
        SELECT tc.table_name, kcu.column_name, ccu.table_name AS foreign_table
        FROM information_schema.table_constraints tc
        JOIN information_schema.key_column_usage kcu
          ON tc.constraint_name = kcu.constraint_name
         AND tc.table_schema = kcu.table_schema
        JOIN information_schema.constraint_column_usage ccu
          ON ccu.constraint_name = tc.constraint_name
         AND ccu.table_schema = tc.table_schema
        WHERE tc.constraint_type = 'FOREIGN KEY' AND tc.table_schema = 'public'
        """,
    )
    present = {(t, c, f) for t, c, f in rows}
    missing = EXPECTED_FOREIGN_KEYS - present

    # The orphan queries run whether or not the constraints are declared.
    # A restore that dropped the constraints is exactly the case where
    # orphaned rows could exist, so skipping the query there would hide the
    # defect the missing constraint allows.
    orphan_problems: list[str] = []
    try:
        orphan_orders = _query(
            connection,
            "SELECT count(*) FROM orders o "
            "LEFT JOIN customers c ON c.id = o.customer_id WHERE c.id IS NULL",
        )[0][0]
        orphan_invoices = _query(
            connection,
            "SELECT count(*) FROM invoices i "
            "LEFT JOIN orders o ON o.id = i.order_id WHERE o.id IS NULL",
        )[0][0]
    except InfrastructureFailure:
        # A missing table was already reported by the schema check; do not
        # report the same defect twice as an infrastructure problem.
        orphan_orders = orphan_invoices = 0
    if orphan_orders:
        orphan_problems.append(f"{orphan_orders} orders reference a missing customer")
    if orphan_invoices:
        orphan_problems.append(f"{orphan_invoices} invoices reference a missing order")

    problems = [f"foreign key {fk} was not restored" for fk in sorted(missing)] + orphan_problems
    args = {
        "expected": "all declared foreign keys restored, with no orphaned rows",
        "actual": f"{len(present)} foreign keys present, {len(orphan_problems)} orphan problems",
        "items_checked": len(EXPECTED_FOREIGN_KEYS),
        "items_failed": len(problems),
        "duration_seconds": timer.elapsed(),
    }
    if problems:
        recorder.failed(
            CHECK_TYPE_DATABASE,
            LEVEL_DATABASE,
            "Referential integrity survived the restore",
            detail=sanitize("; ".join(problems)),
            **args,
        )
    else:
        recorder.passed(
            CHECK_TYPE_DATABASE,
            LEVEL_DATABASE,
            "Referential integrity survived the restore",
            **args,
        )


def _check_row_counts(
    connection, recorder: CheckRecorder, expected: dict[str, int] | None
) -> DatabaseSnapshot:
    timer = Stopwatch()
    counts: dict[str, int] = {}
    for table in EXPECTED_TABLES:
        try:
            # Table names come from this module's own constant, never from a
            # backup or a request.
            counts[table] = _query(connection, f'SELECT count(*) FROM "{table}"')[0][0]
        except InfrastructureFailure:
            counts[table] = -1

    invoice_file_keys: dict[str, str] = {}
    invoice_sizes: dict[str, int] = {}
    if counts.get("invoices", -1) >= 0:
        for number, key, size in _query(
            connection, "SELECT invoice_number, file_key, file_size_bytes FROM invoices"
        ):
            invoice_file_keys[number] = key
            invoice_sizes[key] = int(size)

    problems = [t for t, n in counts.items() if n < 0]
    empty = [t for t, n in counts.items() if n == 0]
    if expected:
        for table, want in expected.items():
            if counts.get(table, -1) != want:
                problems.append(f"{table}: expected {want} rows, found {counts.get(table)}")

    detail = ", ".join(f"{t}={n}" for t, n in counts.items())
    args = {
        "expected": (
            "every expected table is queryable and populated"
            if not expected
            else f"row counts {expected}"
        ),
        "actual": detail,
        "items_checked": len(EXPECTED_TABLES),
        "items_failed": len(problems),
        "duration_seconds": timer.elapsed(),
    }
    if problems:
        recorder.failed(
            CHECK_TYPE_DATABASE,
            LEVEL_DATABASE,
            "Restored tables contain data",
            detail=sanitize("; ".join(problems)),
            **args,
        )
    elif empty:
        # An empty table is not automatically wrong, but it is never something
        # to pass over silently in a recovery report.
        recorder.failed(
            CHECK_TYPE_DATABASE,
            LEVEL_DATABASE,
            "Restored tables contain data",
            detail=f"empty after restore: {', '.join(empty)}",
            **args,
        )
    else:
        recorder.passed(
            CHECK_TYPE_DATABASE,
            LEVEL_DATABASE,
            "Restored tables contain data",
            **args,
        )

    return DatabaseSnapshot(
        row_counts=counts,
        invoice_file_keys=invoice_file_keys,
        invoice_sizes=invoice_sizes,
    )


def _check_sample_queries(connection, recorder: CheckRecorder) -> None:
    """Run the joins the application actually depends on."""
    timer = Stopwatch()
    problems: list[str] = []
    executed = 0
    samples = (
        (
            "customer order join",
            "SELECT c.name, count(o.id) FROM customers c "
            "LEFT JOIN orders o ON o.customer_id = c.id GROUP BY c.name",
        ),
        (
            "invoice detail join",
            "SELECT i.invoice_number, o.total_amount, c.email FROM invoices i "
            "JOIN orders o ON o.id = i.order_id JOIN customers c ON c.id = o.customer_id",
        ),
        (
            "order status aggregate",
            "SELECT status, count(*), coalesce(sum(total_amount), 0) FROM orders GROUP BY status",
        ),
    )
    for name, sql in samples:
        try:
            _query(connection, sql)
            executed += 1
        except InfrastructureFailure as exc:
            problems.append(f"{name}: {sanitize(exc, limit=200)}")

    args = {
        "expected": f"{len(samples)} application queries execute against the restored data",
        "actual": f"{executed} of {len(samples)} succeeded",
        "items_checked": len(samples),
        "items_failed": len(problems),
        "duration_seconds": timer.elapsed(),
    }
    if problems:
        recorder.failed(
            CHECK_TYPE_DATABASE,
            LEVEL_DATABASE,
            "Application queries run against the restored database",
            detail=sanitize("; ".join(problems)),
            **args,
        )
    else:
        recorder.passed(
            CHECK_TYPE_DATABASE,
            LEVEL_DATABASE,
            "Application queries run against the restored database",
            **args,
        )


# ---------------------------------------------------------------------------
# Level 4: cross-service application consistency
# ---------------------------------------------------------------------------


def validate_cross_service_consistency(
    *,
    snapshot: DatabaseSnapshot,
    restored_keys: set[str],
    restored_sizes: dict[str, int],
    recorder: CheckRecorder,
) -> bool:
    """Join the restored database against the restored object store.

    Returns True when every database reference resolves. This is the check
    that distinguishes "the backup restored" from "the application works
    after the restore": a database and a file store can each be perfectly
    intact and still be mutually inconsistent, because they were captured as
    two separate systems.
    """
    timer = Stopwatch()
    referenced = snapshot.invoice_file_keys
    dangling = {
        number: key for number, key in referenced.items() if key not in restored_keys
    }
    orphaned_files = sorted(restored_keys - set(referenced.values()))

    size_mismatches: list[str] = []
    for key, recorded in snapshot.invoice_sizes.items():
        actual = restored_sizes.get(key)
        if actual is not None and recorded != actual:
            size_mismatches.append(
                f"{key}: database records {recorded} bytes, restored file is {actual}"
            )

    problems: list[str] = []
    if dangling:
        sample = ", ".join(f"{n} -> {k}" for n, k in sorted(dangling.items())[:10])
        problems.append(
            f"{len(dangling)} invoice records reference a file that was not restored: {sample}"
        )
    problems.extend(size_mismatches[:10])

    args = {
        "expected": f"all {len(referenced)} invoice file references resolve to a restored file",
        "actual": (
            f"{len(referenced) - len(dangling)} of {len(referenced)} resolved"
            if referenced
            else "no invoice records to check"
        ),
        "items_checked": len(referenced),
        "items_failed": len(dangling) + len(size_mismatches),
        "duration_seconds": timer.elapsed(),
    }
    consistent = not problems
    if problems:
        recorder.failed(
            CHECK_TYPE_CONSISTENCY,
            LEVEL_APPLICATION_CONSISTENCY,
            "Every invoice record resolves to a restored document",
            detail=sanitize("; ".join(problems)),
            **args,
        )
    else:
        recorder.passed(
            CHECK_TYPE_CONSISTENCY,
            LEVEL_APPLICATION_CONSISTENCY,
            "Every invoice record resolves to a restored document",
            **args,
        )

    # Files with no database row are reported separately. They do not break
    # the application, so they are a warning-shaped observation rather than a
    # failure -- but a recovery report that hid them would be incomplete.
    if orphaned_files:
        recorder.passed(
            CHECK_TYPE_CONSISTENCY,
            LEVEL_APPLICATION_CONSISTENCY,
            "Restored files with no database reference",
            expected="every restored file is referenced by an invoice record",
            actual=f"{len(orphaned_files)} unreferenced files restored",
            detail=sanitize(
                "These files restored successfully but no invoice row points at them: "
                + ", ".join(orphaned_files[:10])
            ),
            items_checked=len(restored_keys),
            items_failed=0,
        )

    return consistent


def expected_counts_from_manifest(manifest: dict[str, Any]) -> dict[str, int] | None:
    """File count the manifest promised, for comparison after restore."""
    stats = manifest.get("statistics") or {}
    count = stats.get("file_count")
    return {"files": int(count)} if isinstance(count, int) else None
