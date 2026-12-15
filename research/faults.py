"""Controlled fault injection into disposable research resources.

Three of the scenarios damage the *application state* before a backup is
taken, so the Phase 2 engine captures the damage faithfully rather than
having it inserted into the package afterwards. That distinction matters for
the research: a backup of a broken application is a different object from a
broken backup of a healthy application, and only the first one tells you
whether verification catches what a backup job cannot.

Every function here begins by asserting it owns its target. Fault injection
is code whose purpose is to break things, and it is confined by construction
to the one research database and the one research bucket this process can
reach -- it holds no credentials for anything else.

None of these faults involves an executable, a macro, or any active content.
The invalid PDF is inert text with a PDF header.
"""
from __future__ import annotations

import logging
import random
from dataclasses import dataclass
from typing import Any

from botocore.exceptions import BotoCoreError, ClientError
from sqlalchemy import select, text
from sqlalchemy.orm import sessionmaker

from research import documents
from research.safety import (
    assert_research_bucket,
    assert_research_database,
    assert_research_object_key,
    sanitize,
)
from research.settings import get_settings
from research.workload import WorkloadError, _demo_models

logger = logging.getLogger("research.faults")

# How many invoices a severity level affects. Kept small on purpose: a fault
# that breaks most of a workload is trivially detectable from metadata, and
# would make the dataset easier than the real problem.
AFFECTED_COUNT = {"LOW": 1, "MEDIUM": 2, "HIGH": 5}

# Controlled schema damage, chosen so each one breaks a different level of
# the validation. The table is never the whole schema: a database with no
# tables at all would fail at restore and prove nothing about validation.
SCHEMA_FAULTS = {
    "LOW": (
        "ALTER TABLE invoices DROP COLUMN content_type",
        "a required column is absent from the restored schema",
    ),
    "MEDIUM": (
        "ALTER TABLE invoices DROP COLUMN file_key",
        "the column joining invoices to their documents is absent",
    ),
    "HIGH": (
        "DROP TABLE invoices CASCADE",
        "a required table is absent from the restored schema",
    ),
}


class FaultInjectionError(RuntimeError):
    """Raised when a controlled fault could not be applied."""


@dataclass
class InjectedFault:
    kind: str
    severity: str
    description: str
    affected: list[str]
    details: dict[str, Any]

    def as_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "severity": self.severity,
            "description": self.description,
            "affected": self.affected[:50],
            "affected_count": len(self.affected),
            "details": self.details,
        }


def _session(engine):
    assert_research_database(get_settings().research_postgres_db)
    return sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, future=True)()


def _select_invoices(engine, count: int, seed: int) -> list[tuple[str, str]]:
    """Pick invoices to damage, deterministically for a given seed."""
    _Base, _Customer, _Order, Invoice, *_ = _demo_models()
    session = _session(engine)
    try:
        invoices = list(
            session.execute(select(Invoice).order_by(Invoice.id)).scalars()
        )
    finally:
        session.close()
    if not invoices:
        raise FaultInjectionError("the research workload contains no invoices to damage")
    rng = random.Random(seed)
    chosen = rng.sample(invoices, min(count, len(invoices)))
    return [(invoice.invoice_number, invoice.file_key) for invoice in chosen]


# ---------------------------------------------------------------------------
# Scenario B: a database row whose document is gone
# ---------------------------------------------------------------------------


def inject_missing_referenced_object(
    engine, client, *, severity: str = "MEDIUM", seed: int = 0
) -> InjectedFault:
    """Delete invoice documents while leaving their database rows intact.

    The backup that follows is a *correct* backup of this state. Its
    manifest honestly lists only the objects that existed, every checksum is
    right, and levels 1 to 3 of the verification pass cleanly. It fails at
    level 4, where the restored database's view of the world is finally
    compared against the restored object store's.

    That is the failure this whole project exists to surface, and it is
    invisible to any backup report that only looks at the backup.
    """
    settings = get_settings()
    bucket = assert_research_bucket(settings.research_s3_bucket)
    targets = _select_invoices(engine, AFFECTED_COUNT.get(severity, 2), seed)

    removed: list[str] = []
    for number, key in targets:
        assert_research_object_key(key)
        try:
            client.delete_object(Bucket=bucket, Key=key)
        except (ClientError, BotoCoreError) as exc:
            raise FaultInjectionError(
                f"cannot remove research object: {sanitize(str(exc))}"
            ) from exc
        removed.append(f"{number} -> {key}")

    logger.info(
        "Fault injected",
        extra={"context": {"kind": "MISSING_REFERENCED_OBJECT", "count": len(removed)}},
    )
    return InjectedFault(
        kind="MISSING_REFERENCED_OBJECT",
        severity=severity,
        description=(
            f"{len(removed)} invoice document(s) deleted from research storage; the "
            "invoice rows still reference them"
        ),
        affected=removed,
        details={"deleted_object_keys": [key for _, key in targets]},
    )


# ---------------------------------------------------------------------------
# Scenario F: a document that is not a valid PDF
# ---------------------------------------------------------------------------


def inject_invalid_pdf(
    engine, client, *, severity: str = "LOW", seed: int = 0
) -> InjectedFault:
    """Replace invoice documents with structurally invalid PDF content.

    The row's recorded size is updated to match the new bytes, so nothing is
    inconsistent before the backup runs. The capture records a correct
    checksum of genuinely invalid content: byte integrity passes, format
    validation fails.
    """
    settings = get_settings()
    bucket = assert_research_bucket(settings.research_s3_bucket)
    _Base, _Customer, _Order, Invoice, *_ = _demo_models()
    targets = _select_invoices(engine, AFFECTED_COUNT.get(severity, 1), seed)

    session = _session(engine)
    replaced: list[str] = []
    try:
        for number, key in targets:
            assert_research_object_key(key)
            body = documents.invalid_pdf_bytes(number, size_bytes=4096)
            try:
                client.put_object(
                    Bucket=bucket, Key=key, Body=body, ContentType="application/pdf"
                )
            except (ClientError, BotoCoreError) as exc:
                raise FaultInjectionError(
                    f"cannot replace research object: {sanitize(str(exc))}"
                ) from exc
            invoice = session.execute(
                select(Invoice).where(Invoice.invoice_number == number)
            ).scalar_one_or_none()
            if invoice is not None:
                invoice.file_size_bytes = len(body)
            replaced.append(f"{number} -> {key}")
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()

    return InjectedFault(
        kind="INVALID_PDF",
        severity=severity,
        description=(
            f"{len(replaced)} invoice document(s) replaced with structurally invalid "
            "PDF content; recorded sizes updated so the state is internally consistent"
        ),
        affected=replaced,
        details={"content": "inert text with a PDF header; no active content"},
    )


# ---------------------------------------------------------------------------
# Scenario E: a schema incompatible with the expected application version
# ---------------------------------------------------------------------------


def inject_schema_incompatibility(
    engine, *, severity: str = "HIGH", seed: int = 0
) -> InjectedFault:
    """Apply controlled schema damage to the research database.

    The statement comes from a fixed table keyed by severity. Nothing from a
    configuration file, a scenario name or any other caller-supplied string
    is interpolated into SQL here, so there is no path from research input
    to arbitrary DDL.

    The demonstration application's schema is untouched: this runs against
    the research database, on a separate PostgreSQL instance, and the
    ownership assertion refuses anything else.
    """
    settings = get_settings()
    database = assert_research_database(settings.research_postgres_db)
    statement, description = SCHEMA_FAULTS.get(severity, SCHEMA_FAULTS["HIGH"])

    try:
        with engine.begin() as connection:
            connection.execute(text(statement))
    except Exception as exc:  # noqa: BLE001 - surfaced as a scenario setup failure
        raise FaultInjectionError(
            f"cannot apply the controlled schema change: {sanitize(str(exc))}"
        ) from exc

    logger.info(
        "Fault injected",
        extra={
            "context": {
                "kind": "SCHEMA_INCOMPATIBILITY",
                "severity": severity,
                "database": database,
            }
        },
    )
    return InjectedFault(
        kind="SCHEMA_INCOMPATIBILITY",
        severity=severity,
        description=description,
        affected=[statement],
        details={
            "statement": statement,
            "database": database,
            "note": (
                "applied to the disposable research database only; the "
                "demonstration application's schema is on a different server and "
                "is never altered"
            ),
        },
    )


# ---------------------------------------------------------------------------
# Scenario H: unusual metadata, no fault
# ---------------------------------------------------------------------------


def grow_workload_unusually(
    engine, client, *, seed: int, base_orders: int
) -> dict[str, Any]:
    """Add a large, legitimate burst of oversized invoices.

    No fault is injected. The workload remains fully consistent and the
    backup should verify. Its metadata, though, looks alarming: a large jump
    in size, object count and capture duration.

    Without rows like this a model would learn that "unusual means broken",
    which is exactly the wrong lesson and the reason this scenario exists.
    """
    from research.workload import generate_workload

    rng = random.Random(seed)
    extra_orders = max(20, int(base_orders * rng.uniform(0.8, 1.5)))
    summary = generate_workload(
        engine,
        client,
        customers=rng.randint(3, 8),
        orders=extra_orders,
        # Deliberately large but entirely valid documents.
        invoice_min_kb=60,
        invoice_max_kb=160,
        seed=seed,
        start_order_index=10_000,
    )
    return {
        "kind": "UNUSUAL_BUT_HEALTHY",
        "description": (
            f"added {summary.orders} oversized but valid invoice(s); the workload "
            "remains fully consistent and is expected to verify"
        ),
        "summary": summary.as_dict(),
    }


INJECTORS = {
    "MISSING_REFERENCED_OBJECT": inject_missing_referenced_object,
    "INVALID_PDF": inject_invalid_pdf,
}


__all__ = [
    "AFFECTED_COUNT",
    "INJECTORS",
    "SCHEMA_FAULTS",
    "FaultInjectionError",
    "InjectedFault",
    "WorkloadError",
    "grow_workload_unusually",
    "inject_invalid_pdf",
    "inject_missing_referenced_object",
    "inject_schema_incompatibility",
]
