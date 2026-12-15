"""Business logic shared by the demo API and the seed script."""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app import storage
from app.config import get_settings
from app.models import Customer, Invoice, Order
from app.pdf import render_invoice_pdf

logger = logging.getLogger(__name__)


class OrderCreationError(RuntimeError):
    """Raised when an order/invoice/PDF could not be created consistently."""


def invoice_number_for_order(order_id: int) -> str:
    return f"INV-{order_id:03d}"


def file_key_for_invoice(invoice_number: str) -> str:
    return f"{get_settings().invoice_prefix}/{invoice_number}.pdf"


def next_invoice_number(session: Session) -> str:
    """Allocate the next free invoice number.

    Invoice numbers follow the order id, which keeps seeded and API-created
    invoices consistent and makes re-seeding idempotent.
    """
    max_id = session.execute(select(func.max(Order.id))).scalar() or 0
    return invoice_number_for_order(max_id)


def create_order_with_invoice(
    session: Session,
    *,
    customer_id: int,
    total_amount: Decimal,
    status: str = "pending",
) -> tuple[Order, Invoice]:
    """Create an order, its invoice record and the corresponding PDF object.

    Consistency strategy: the row data is flushed (not committed) first so the
    order id is known, the PDF is written to object storage, and only then is
    the transaction committed. If the storage write fails the transaction is
    rolled back, leaving no order row. If the commit fails after the upload,
    the uploaded object is removed so no orphan is left behind.
    """
    customer = session.get(Customer, customer_id)
    if customer is None:
        raise LookupError(f"customer {customer_id} does not exist")

    order = Order(customer_id=customer_id, total_amount=total_amount, status=status)
    session.add(order)
    session.flush()

    invoice_number = invoice_number_for_order(order.id)
    file_key = file_key_for_invoice(invoice_number)

    pdf_bytes = render_invoice_pdf(
        invoice_number=invoice_number,
        order_id=order.id,
        order_status=order.status,
        order_created_at=order.created_at or datetime.now(timezone.utc),
        customer_name=customer.name,
        customer_email=customer.email,
        total_amount=Decimal(total_amount),
    )

    invoice = Invoice(
        order_id=order.id,
        invoice_number=invoice_number,
        file_key=file_key,
        file_size_bytes=len(pdf_bytes),
        content_type="application/pdf",
    )
    session.add(invoice)
    session.flush()

    try:
        storage.put_object(file_key, pdf_bytes, "application/pdf")
    except storage.StorageError as exc:
        session.rollback()
        logger.error(
            "Order creation aborted: object storage write failed",
            extra={"context": {"customer_id": customer_id, "file_key": file_key}},
        )
        raise OrderCreationError("object storage is unavailable; order was not created") from exc

    try:
        session.commit()
    except SQLAlchemyError as exc:
        session.rollback()
        storage.delete_object(file_key)
        logger.error(
            "Order creation aborted: database commit failed, uploaded object removed",
            extra={"context": {"customer_id": customer_id, "file_key": file_key}},
        )
        raise OrderCreationError("database commit failed; order was not created") from exc

    session.refresh(order)
    session.refresh(invoice)
    logger.info(
        "Order and invoice created",
        extra={
            "context": {
                "order_id": order.id,
                "invoice_number": invoice_number,
                "file_key": file_key,
                "file_size_bytes": invoice.file_size_bytes,
            }
        },
    )
    return order, invoice
