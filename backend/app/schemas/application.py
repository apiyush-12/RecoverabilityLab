"""Request/response schemas for application registration."""
from __future__ import annotations

import re
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

Environment = Literal["development", "staging", "production"]
Criticality = Literal["low", "medium", "high", "critical"]
DatabaseType = Literal["postgresql"]
StorageType = Literal["s3_compatible"]

APPLICATION_ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]{2,63}$")


class ApplicationBase(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    description: str | None = Field(None, max_length=2000)
    environment: Environment = "development"
    criticality: Criticality = "medium"
    database_type: DatabaseType = "postgresql"
    database_connection_ref: str = Field(..., min_length=1, max_length=64)
    storage_type: StorageType = "s3_compatible"
    storage_connection_ref: str = Field(..., min_length=1, max_length=64)
    storage_bucket: str = Field(..., min_length=3, max_length=200)
    health_check_ref: str = Field(..., min_length=1, max_length=128)


class ApplicationCreate(ApplicationBase):
    application_id: str = Field(..., min_length=3, max_length=64)

    @field_validator("application_id")
    @classmethod
    def _valid_id(cls, value: str) -> str:
        if not APPLICATION_ID_PATTERN.match(value):
            raise ValueError(
                "application_id must be lowercase alphanumeric with '-' or '_' (3-64 characters)"
            )
        return value


class ApplicationUpdate(BaseModel):
    """All fields optional; application_id is immutable."""

    name: str | None = Field(None, min_length=1, max_length=200)
    description: str | None = Field(None, max_length=2000)
    environment: Environment | None = None
    criticality: Criticality | None = None
    database_type: DatabaseType | None = None
    database_connection_ref: str | None = Field(None, min_length=1, max_length=64)
    storage_type: StorageType | None = None
    storage_connection_ref: str | None = Field(None, min_length=1, max_length=64)
    storage_bucket: str | None = Field(None, min_length=3, max_length=200)
    health_check_ref: str | None = Field(None, min_length=1, max_length=128)


class ConnectionSummary(BaseModel):
    """Non-secret description of a configured connection."""

    ref: str
    label: str
    host: str | None = None
    port: int | None = None
    database: str | None = None
    username: str | None = None
    endpoint_url: str | None = None
    region: str | None = None
    default_bucket: str | None = None


class ApplicationOut(ApplicationBase):
    model_config = ConfigDict(from_attributes=True)

    application_id: str
    created_at: datetime
    updated_at: datetime
    database_connection: ConnectionSummary | None = None
    storage_connection: ConnectionSummary | None = None
    health_check_url: str | None = None


class CheckResult(BaseModel):
    name: str
    status: Literal["healthy", "unhealthy", "unknown"]
    detail: str
    latency_ms: float | None = None


class ConnectionTestResult(BaseModel):
    application_id: str
    overall_status: Literal["healthy", "degraded", "unhealthy"]
    checked_at: datetime
    checks: list[CheckResult]


class ApplicationHealthResult(ConnectionTestResult):
    pass


class ConnectionOptions(BaseModel):
    """Connection references an operator may select when registering an app."""

    database_connections: list[ConnectionSummary]
    storage_connections: list[ConnectionSummary]
    health_check_refs: list[str]
