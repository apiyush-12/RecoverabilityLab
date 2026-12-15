"""Demonstration invoice-management application.

This service represents the company's production workload that
RecoverabilityLab protects. It is deliberately independent from the
RecoverabilityLab control plane.
"""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, Response, status
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, selectinload

from app import storage
from app.config import get_settings
from app.db import SessionLocal, create_schema, engine, get_db
from app.logging_config import configure_logging
from app.models import Customer, Invoice, Order
from app.schemas import (
    CustomerOut,
    HealthOut,
    InvoiceOut,
    OrderCreate,
    OrderDetailOut,
    OrderOut,
)
from app.internal_api import router as internal_router
from app.services import OrderCreationError, create_order_with_invoice
from app.write_gate import WritesPausedError, write_gate

settings = get_settings()
configure_logging(settings.log_level)
logger = logging.getLogger("demo_app")


@asynccontextmanager
async def lifespan(_: FastAPI):
    create_schema()
    storage.ensure_bucket()
    if settings.seed_on_startup:
        from seed.seed_data import seed  # imported lazily to keep startup light

        session = SessionLocal()
        try:
            summary = seed(session)
            logger.info("Startup seeding finished", extra={"context": summary})
        except Exception:  # pragma: no cover - startup diagnostics
            logger.exception("Startup seeding failed")
        finally:
            session.close()
    yield


app = FastAPI(
    title="Demo Invoice Management API",
    description="Synthetic company workload protected by RecoverabilityLab.",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # local development lab only
    allow_credentials=False,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["*"],
)

app.include_router(internal_router)


@app.get("/health", response_model=HealthOut, tags=["health"])
def health() -> HealthOut:
    checks: dict[str, str] = {}

    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
        checks["postgresql"] = "healthy"
    except SQLAlchemyError:
        logger.error("Demo application health check failed for PostgreSQL")
        checks["postgresql"] = "unhealthy"

    try:
        storage.get_s3_client().head_bucket(Bucket=settings.s3_bucket)
        checks["object_storage"] = "healthy"
    except Exception:
        logger.error("Demo application health check failed for object storage")
        checks["object_storage"] = "unhealthy"

    gate = write_gate.status()
    checks["writes"] = "paused" if gate.paused else "accepting"

    unhealthy = [
        name
        for name, value in checks.items()
        if name != "writes" and value != "healthy"
    ]
    dependency_checks = [name for name in checks if name != "writes"]
    if not unhealthy:
        overall = "healthy"
    elif len(unhealthy) == len(dependency_checks):
        overall = "unhealthy"
    else:
        overall = "degraded"
    return HealthOut(status=overall, service="demo-invoice-api", checks=checks)


@app.get("/customers", response_model=list[CustomerOut], tags=["customers"])
def list_customers(db: Session = Depends(get_db)) -> list[Customer]:
    return list(db.execute(select(Customer).order_by(Customer.id)).scalars())


@app.get("/orders", response_model=list[OrderOut], tags=["orders"])
def list_orders(db: Session = Depends(get_db)) -> list[Order]:
    return list(db.execute(select(Order).order_by(Order.id)).scalars())


@app.get("/orders/{order_id}", response_model=OrderDetailOut, tags=["orders"])
def get_order(order_id: int, db: Session = Depends(get_db)) -> Order:
    order = db.execute(
        select(Order)
        .options(selectinload(Order.customer), selectinload(Order.invoice))
        .where(Order.id == order_id)
    ).scalar_one_or_none()
    if order is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Order not found")
    return order


@app.post(
    "/orders",
    response_model=OrderDetailOut,
    status_code=status.HTTP_201_CREATED,
    tags=["orders"],
)
def create_order(payload: OrderCreate, db: Session = Depends(get_db)) -> Order:
    try:
        # Mutating operations participate in the coordinated backup boundary.
        with write_gate.write_operation():
            order, _ = create_order_with_invoice(
                db,
                customer_id=payload.customer_id,
                total_amount=payload.total_amount,
                status=payload.status,
            )
    except WritesPausedError as exc:
        logger.info("Order creation rejected while writes are paused for a backup")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
            headers={"Retry-After": "10"},
        ) from exc
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc
    except OrderCreationError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc

    return db.execute(
        select(Order)
        .options(selectinload(Order.customer), selectinload(Order.invoice))
        .where(Order.id == order.id)
    ).scalar_one()


@app.get("/invoices", response_model=list[InvoiceOut], tags=["invoices"])
def list_invoices(db: Session = Depends(get_db)) -> list[Invoice]:
    return list(db.execute(select(Invoice).order_by(Invoice.id)).scalars())


@app.get("/invoices/{invoice_id}", response_model=InvoiceOut, tags=["invoices"])
def get_invoice(invoice_id: int, db: Session = Depends(get_db)) -> Invoice:
    invoice = db.get(Invoice, invoice_id)
    if invoice is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Invoice not found")
    return invoice


@app.get("/invoices/{invoice_id}/download", tags=["invoices"])
def download_invoice(invoice_id: int, db: Session = Depends(get_db)) -> Response:
    invoice = db.get(Invoice, invoice_id)
    if invoice is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Invoice not found")

    try:
        body, content_type = storage.get_object(invoice.file_key)
    except FileNotFoundError as exc:
        logger.error(
            "Invoice PDF missing from object storage",
            extra={"context": {"invoice_id": invoice.id, "file_key": invoice.file_key}},
        )
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Invoice document is not present in object storage",
        ) from exc
    except storage.StorageError as exc:
        logger.error(
            "Invoice download failed",
            extra={"context": {"invoice_id": invoice.id, "file_key": invoice.file_key}},
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Object storage is unavailable",
        ) from exc

    return Response(
        content=body,
        media_type=content_type or "application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="{invoice.invoice_number}.pdf"',
            "Content-Length": str(len(body)),
        },
    )
