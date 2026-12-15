"""Idempotent synthetic seed data for the demo invoice application.

Creates 10 fictional customers, 20 orders, 20 invoice records and 20 real PDF
objects. Re-running it never duplicates rows: customers are matched on their
unique email, orders are created only until the target count is reached, and
missing invoice rows or missing PDF objects are repaired in place.
"""
from __future__ import annotations

import logging
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import storage
from app.models import Customer, Invoice, Order
from app.pdf import render_invoice_pdf
from app.services import file_key_for_invoice, invoice_number_for_order

logger = logging.getLogger("demo_app.seed")

TARGET_CUSTOMERS = 10
TARGET_ORDERS = 20

# Entirely fictional customer records.
CUSTOMERS: list[tuple[str, str]] = [
    ("Ada Fieldstone", "ada.fieldstone@example-invoices.test"),
    ("Bruno Castellan", "bruno.castellan@example-invoices.test"),
    ("Chandra Velayudhan", "chandra.velayudhan@example-invoices.test"),
    ("Dagny Holloway", "dagny.holloway@example-invoices.test"),
    ("Eero Lindqvist", "eero.lindqvist@example-invoices.test"),
    ("Farida Benali", "farida.benali@example-invoices.test"),
    ("Gustavo Peralta", "gustavo.peralta@example-invoices.test"),
    ("Hanne Vikstrom", "hanne.vikstrom@example-invoices.test"),
    ("Ishaan Raghunathan", "ishaan.raghunathan@example-invoices.test"),
    ("Juniper Oyelaran", "juniper.oyelaran@example-invoices.test"),
]

# Deterministic synthetic order values: (customer index, amount, status).
ORDERS: list[tuple[int, str, str]] = [
    (0, "1249.50", "paid"),
    (1, "318.00", "pending"),
    (2, "2740.75", "shipped"),
    (3, "89.99", "paid"),
    (4, "1560.20", "pending"),
    (5, "432.10", "cancelled"),
    (6, "7820.00", "paid"),
    (7, "215.45", "shipped"),
    (8, "999.99", "pending"),
    (9, "3410.60", "paid"),
    (0, "150.00", "pending"),
    (1, "4875.25", "shipped"),
    (2, "62.40", "paid"),
    (3, "1180.00", "pending"),
    (4, "505.55", "paid"),
    (5, "2299.90", "shipped"),
    (6, "77.25", "pending"),
    (7, "6150.00", "paid"),
    (8, "340.80", "cancelled"),
    (9, "1875.35", "shipped"),
]


def _ensure_customers(session: Session) -> list[Customer]:
    existing = {
        customer.email: customer
        for customer in session.execute(select(Customer)).scalars()
    }
    created = 0
    ordered: list[Customer] = []
    for name, email in CUSTOMERS:
        customer = existing.get(email)
        if customer is None:
            customer = Customer(name=name, email=email)
            session.add(customer)
            created += 1
        ordered.append(customer)
    session.flush()
    if created:
        logger.info("Seeded customers", extra={"context": {"created": created}})
    return ordered


def _ensure_orders(session: Session, customers: list[Customer]) -> list[Order]:
    existing_count = session.execute(select(func.count()).select_from(Order)).scalar_one()
    created = 0
    for customer_index, amount, status in ORDERS[existing_count:TARGET_ORDERS]:
        session.add(
            Order(
                customer_id=customers[customer_index].id,
                total_amount=Decimal(amount),
                status=status,
            )
        )
        created += 1
    session.flush()
    if created:
        logger.info("Seeded orders", extra={"context": {"created": created}})
    return list(session.execute(select(Order).order_by(Order.id)).scalars())


def _ensure_invoices(session: Session, orders: list[Order]) -> dict[str, int]:
    """Guarantee every order has an invoice row and a matching PDF object."""
    invoices_by_order = {
        invoice.order_id: invoice
        for invoice in session.execute(select(Invoice)).scalars()
    }
    created_rows = 0
    uploaded_objects = 0

    for order in orders:
        invoice = invoices_by_order.get(order.id)
        invoice_number = invoice.invoice_number if invoice else invoice_number_for_order(order.id)
        file_key = invoice.file_key if invoice else file_key_for_invoice(invoice_number)

        needs_object = not storage.object_exists(file_key)
        if invoice is not None and not needs_object:
            continue

        pdf_bytes = render_invoice_pdf(
            invoice_number=invoice_number,
            order_id=order.id,
            order_status=order.status,
            order_created_at=order.created_at,
            customer_name=order.customer.name,
            customer_email=order.customer.email,
            total_amount=Decimal(order.total_amount),
        )
        if needs_object:
            storage.put_object(file_key, pdf_bytes, "application/pdf")
            uploaded_objects += 1

        if invoice is None:
            session.add(
                Invoice(
                    order_id=order.id,
                    invoice_number=invoice_number,
                    file_key=file_key,
                    file_size_bytes=len(pdf_bytes),
                    content_type="application/pdf",
                )
            )
            created_rows += 1
        else:
            invoice.file_size_bytes = len(pdf_bytes)

    session.flush()
    return {"invoice_rows_created": created_rows, "pdf_objects_uploaded": uploaded_objects}


def verify(session: Session) -> dict[str, object]:
    """Confirm every invoice record references an existing PDF object."""
    invoices = list(session.execute(select(Invoice).order_by(Invoice.id)).scalars())
    missing = [inv.invoice_number for inv in invoices if not storage.object_exists(inv.file_key)]
    return {
        "invoice_count": len(invoices),
        "missing_objects": missing,
        "all_invoices_have_objects": not missing,
    }


def seed(session: Session) -> dict[str, object]:
    storage.ensure_bucket()
    customers = _ensure_customers(session)
    orders = _ensure_orders(session, customers)
    invoice_summary = _ensure_invoices(session, orders)
    session.commit()

    summary: dict[str, object] = {
        "customers": session.execute(select(func.count()).select_from(Customer)).scalar_one(),
        "orders": session.execute(select(func.count()).select_from(Order)).scalar_one(),
        "invoices": session.execute(select(func.count()).select_from(Invoice)).scalar_one(),
        **invoice_summary,
    }
    summary.update(verify(session))
    return summary


def main() -> int:
    from app.config import get_settings
    from app.db import SessionLocal, create_schema
    from app.logging_config import configure_logging

    configure_logging(get_settings().log_level)
    create_schema()
    session = SessionLocal()
    try:
        summary = seed(session)
    finally:
        session.close()

    logger.info("Seeding complete", extra={"context": summary})
    print("Seed summary:")
    for key, value in summary.items():
        print(f"  {key}: {value}")
    return 0 if summary.get("all_invoices_have_objects") else 1


if __name__ == "__main__":
    raise SystemExit(main())
