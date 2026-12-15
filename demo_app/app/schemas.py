"""Pydantic request/response schemas for the demo application API."""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

OrderStatus = Literal["pending", "paid", "shipped", "cancelled"]


class CustomerOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    email: str
    created_at: datetime


class InvoiceOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    order_id: int
    invoice_number: str
    file_key: str
    file_size_bytes: int
    content_type: str
    created_at: datetime


class OrderOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    customer_id: int
    total_amount: Decimal
    status: OrderStatus
    created_at: datetime


class OrderDetailOut(OrderOut):
    customer: CustomerOut
    invoice: InvoiceOut | None = None


class OrderCreate(BaseModel):
    customer_id: int = Field(..., ge=1)
    total_amount: Decimal = Field(..., ge=0, le=Decimal("9999999999.99"))
    status: OrderStatus = "pending"


class HealthOut(BaseModel):
    status: Literal["healthy", "degraded", "unhealthy"]
    service: str
    checks: dict[str, str]


class ErrorOut(BaseModel):
    detail: str
