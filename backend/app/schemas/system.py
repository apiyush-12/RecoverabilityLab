"""Schemas for health and system status endpoints."""
from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel

ServiceStatus = Literal["healthy", "unhealthy", "unknown"]


class HealthOut(BaseModel):
    status: Literal["healthy", "degraded", "unhealthy"]
    service: str
    version: str
    checked_at: datetime
    checks: dict[str, ServiceStatus]


class ServiceDetail(BaseModel):
    status: ServiceStatus
    detail: str
    latency_ms: float | None = None


class SystemStatusOut(BaseModel):
    overall_status: Literal["healthy", "degraded", "unhealthy"]
    checked_at: datetime
    registered_applications: int
    services: dict[str, ServiceStatus]
    details: dict[str, ServiceDetail]
