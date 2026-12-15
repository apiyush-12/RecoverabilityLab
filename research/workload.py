"""Synthetic workload generation in the research environment.

The generated workload uses the demonstration application's own schema and
models, so a research backup is the same shape as a real one and the Phase 3
verification worker needs no special case for it. What varies is scale,
document size and the growth pattern between captures -- the dimensions the
dataset needs variation along.

Every write in this module is preceded by an ownership assertion. The
generator can reach exactly one database and one bucket, and it refuses to
act on anything else even if misconfigured to point at it.

All generated people, companies, addresses and amounts are fictional.
"""
from __future__ import annotations

import logging
import random
from dataclasses import dataclass, field
from decimal import Decimal

import boto3
from botocore.client import Config
from botocore.exceptions import BotoCoreError, ClientError
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session, sessionmaker

from research import documents
from research.safety import (
    assert_research_bucket,
    assert_research_database,
    assert_research_object_key,
    sanitize,
)
from research.settings import get_settings

logger = logging.getLogger("research.workload")

# Fictional name parts. Combined deterministically from the scenario seed.
FIRST_NAMES = (
    "Ada", "Bruno", "Chandra", "Dagny", "Eero", "Farida", "Gustavo", "Hanne",
    "Ishaan", "Juniper", "Kemal", "Lioba", "Mateus", "Noor", "Oskar", "Priya",
    "Quentin", "Rosalind", "Soren", "Thandiwe", "Ulf", "Valentina", "Wen",
    "Xiomara", "Yusuf", "Zofia",
)
LAST_NAMES = (
    "Fieldstone", "Castellan", "Velayudhan", "Holloway", "Lindqvist", "Benali",
    "Peralta", "Vikstrom", "Raghunathan", "Oyelaran", "Marchetti", "Okonkwo",
    "Halvorsen", "Nakamura", "Duarte", "Szabo", "Ferreira", "Albright",
)
EMAIL_DOMAIN = "example-research.test"
ORDER_STATUSES = ("pending", "paid", "shipped", "cancelled")


class WorkloadError(RuntimeError):
    """Raised when a synthetic workload could not be generated."""


@dataclass
class WorkloadSummary:
    customers: int = 0
    orders: int = 0
    invoices: int = 0
    objects_written: int = 0
    bytes_written: int = 0
    largest_object_bytes: int = 0
    invoice_keys: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, object]:
        return {
            "customers": self.customers,
            "orders": self.orders,
            "invoices": self.invoices,
            "objects_written": self.objects_written,
            "bytes_written": self.bytes_written,
            "largest_object_bytes": self.largest_object_bytes,
        }


# ---------------------------------------------------------------------------
# Connections, both ownership-checked
# ---------------------------------------------------------------------------


def _demo_models():
    """Import the demonstration application's models.

    They live in the image at ``DEMO_APP_SOURCE_DIR``, the same arrangement
    the verification worker uses. Failing here means the research image was
    built without the demo application source, which is a deployment fault
    and not something to paper over with a second schema definition.
    """
    try:
        from app.models import Base, Customer, Invoice, Order  # type: ignore
        from app.services import file_key_for_invoice, invoice_number_for_order  # type: ignore
    except ImportError as exc:  # pragma: no cover - deployment fault
        raise WorkloadError(
            "the demonstration application's models are not importable; the "
            "research image must include demo_app/app on its PYTHONPATH"
        ) from exc
    return Base, Customer, Order, Invoice, invoice_number_for_order, file_key_for_invoice


def build_engine():
    settings = get_settings()
    assert_research_database(settings.research_postgres_db)
    if not settings.research_postgres_password:
        raise WorkloadError("no research database password is configured")
    return create_engine(
        settings.database_url,
        pool_pre_ping=True,
        future=True,
        connect_args={"connect_timeout": 10},
    )


def build_storage_client():
    settings = get_settings()
    assert_research_bucket(settings.research_s3_bucket)
    if not settings.research_s3_secret_key:
        raise WorkloadError("no research object-storage credentials are configured")
    return boto3.client(
        "s3",
        endpoint_url=settings.research_s3_endpoint_url,
        aws_access_key_id=settings.research_s3_access_key,
        aws_secret_access_key=settings.research_s3_secret_key,
        region_name=settings.research_s3_region,
        config=Config(
            signature_version="s3v4",
            s3={"addressing_style": "path"},
            retries={"max_attempts": 3, "mode": "standard"},
            connect_timeout=10,
            read_timeout=60,
        ),
    )


def ensure_bucket(client) -> str:
    settings = get_settings()
    bucket = assert_research_bucket(settings.research_s3_bucket)
    try:
        client.head_bucket(Bucket=bucket)
        return bucket
    except ClientError as exc:
        status = exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
        if status not in (403, 404):
            raise WorkloadError(f"cannot inspect research bucket: {sanitize(str(exc))}") from exc
    try:
        client.create_bucket(Bucket=bucket)
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code")
        if code not in ("BucketAlreadyOwnedByYou", "BucketAlreadyExists"):
            raise WorkloadError(f"cannot create research bucket: {code}") from exc
    return bucket


# ---------------------------------------------------------------------------
# Reset and generate
# ---------------------------------------------------------------------------


def reset_workload(engine, client) -> dict[str, int]:
    """Empty the research database and bucket.

    Scoped twice over: the engine and client are only ever built for the
    configured research resources, and the ownership assertions run again
    here because this is the destructive path.
    """
    settings = get_settings()
    assert_research_database(settings.research_postgres_db)
    bucket = assert_research_bucket(settings.research_s3_bucket)
    Base, *_ = _demo_models()

    with engine.begin() as connection:
        # Recreate rather than DELETE, so a scenario that damaged the schema
        # leaves nothing behind for the next one.
        Base.metadata.drop_all(bind=connection)
        Base.metadata.create_all(bind=connection)

    removed = 0
    paginator = client.get_paginator("list_objects_v2")
    for page in paginator.paginate(Bucket=bucket):
        batch = [{"Key": item["Key"]} for item in page.get("Contents", []) or []]
        if not batch:
            continue
        client.delete_objects(Bucket=bucket, Delete={"Objects": batch})
        removed += len(batch)

    logger.info(
        "Research workload reset",
        extra={"context": {"database": settings.research_postgres_db, "objects_removed": removed}},
    )
    return {"objects_removed": removed}


def ensure_schema(engine) -> None:
    Base, *_ = _demo_models()
    assert_research_database(get_settings().research_postgres_db)
    Base.metadata.create_all(bind=engine)


def generate_workload(
    engine,
    client,
    *,
    customers: int,
    orders: int,
    invoice_min_kb: int,
    invoice_max_kb: int,
    seed: int,
    start_order_index: int = 0,
) -> WorkloadSummary:
    """Create customers, orders, invoices and real PDF objects.

    Rows and documents are written together and the invariant the research
    depends on holds at the end: every invoice row references an object that
    exists. Faults are introduced afterwards, deliberately, by
    :mod:`research.faults` -- never by this function failing halfway.
    """
    settings = get_settings()
    bucket = ensure_bucket(client)
    assert_research_database(settings.research_postgres_db)
    (
        _Base,
        Customer,
        Order,
        Invoice,
        invoice_number_for_order,
        file_key_for_invoice,
    ) = _demo_models()

    ensure_schema(engine)
    rng = random.Random(seed)
    summary = WorkloadSummary()
    maker = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, future=True)
    session: Session = maker()

    try:
        existing_customers = list(session.execute(select(Customer)).scalars())
        created: list = list(existing_customers)
        for index in range(customers):
            first = FIRST_NAMES[rng.randrange(len(FIRST_NAMES))]
            last = LAST_NAMES[rng.randrange(len(LAST_NAMES))]
            serial = start_order_index + index
            customer = Customer(
                name=f"{first} {last}",
                # Serial-qualified so re-running against an existing workload
                # cannot collide on the unique email.
                email=f"{first.lower()}.{last.lower()}.{seed}.{serial}@{EMAIL_DOMAIN}",
            )
            session.add(customer)
            created.append(customer)
            summary.customers += 1
        session.flush()

        if not created:
            raise WorkloadError("no customers are available to attach orders to")

        for index in range(orders):
            customer = created[rng.randrange(len(created))]
            order = Order(
                customer_id=customer.id,
                total_amount=Decimal(f"{rng.randint(25, 950000) / 100:.2f}"),
                status=ORDER_STATUSES[rng.randrange(len(ORDER_STATUSES))],
            )
            session.add(order)
            session.flush()

            number = invoice_number_for_order(order.id)
            key = assert_research_object_key(file_key_for_invoice(number))
            target_kb = rng.randint(invoice_min_kb, max(invoice_min_kb, invoice_max_kb))
            body = documents.render_sized_invoice(
                invoice_number=number,
                order_id=order.id,
                customer_name=customer.name,
                total_amount=Decimal(order.total_amount),
                target_kb=target_kb,
                seed=seed + order.id,
            )
            _put(client, bucket, key, body)

            session.add(
                Invoice(
                    order_id=order.id,
                    invoice_number=number,
                    file_key=key,
                    file_size_bytes=len(body),
                    content_type="application/pdf",
                )
            )
            summary.orders += 1
            summary.invoices += 1
            summary.objects_written += 1
            summary.bytes_written += len(body)
            summary.largest_object_bytes = max(summary.largest_object_bytes, len(body))
            summary.invoice_keys.append(key)
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()

    logger.info("Research workload generated", extra={"context": summary.as_dict()})
    return summary


def _put(client, bucket: str, key: str, body: bytes) -> None:
    assert_research_bucket(bucket)
    assert_research_object_key(key)
    try:
        client.put_object(Bucket=bucket, Key=key, Body=body, ContentType="application/pdf")
    except (ClientError, BotoCoreError) as exc:
        raise WorkloadError(f"cannot write research object: {sanitize(str(exc))}") from exc


def count_rows(engine) -> dict[str, int]:
    """Row counts straight from the research database."""
    assert_research_database(get_settings().research_postgres_db)
    counts: dict[str, int] = {}
    with engine.connect() as connection:
        for table in ("customers", "orders", "invoices"):
            try:
                counts[table] = int(
                    connection.execute(text(f"SELECT count(*) FROM {table}")).scalar_one()
                )
            except Exception:  # noqa: BLE001 - a missing table is a valid state here
                counts[table] = -1
    return counts


def verify_invariants(engine, client) -> dict[str, object]:
    """Confirm every invoice row references an object that exists.

    Used to assert that a healthy workload really is healthy before it is
    backed up. A HEALTHY scenario whose workload was already broken would
    put a mislabelled row into the dataset.
    """
    settings = get_settings()
    bucket = assert_research_bucket(settings.research_s3_bucket)
    _Base, _Customer, _Order, Invoice, *_ = _demo_models()
    maker = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, future=True)
    session = maker()
    missing: list[str] = []
    try:
        invoices = list(session.execute(select(Invoice)).scalars())
        for invoice in invoices:
            try:
                client.head_object(Bucket=bucket, Key=invoice.file_key)
            except ClientError:
                missing.append(invoice.file_key)
    finally:
        session.close()
    return {
        "invoice_count": len(invoices),
        "missing_objects": missing[:50],
        "missing_count": len(missing),
        "all_invoices_have_objects": not missing,
    }


__all__ = [
    "WorkloadError",
    "WorkloadSummary",
    "build_engine",
    "build_storage_client",
    "count_rows",
    "ensure_bucket",
    "ensure_schema",
    "generate_workload",
    "reset_workload",
    "verify_invariants",
]
