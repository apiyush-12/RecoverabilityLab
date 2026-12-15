"""Internal backup-coordination endpoints.

These are not part of the company application's public API. They exist so the
RecoverabilityLab backup worker can establish a consistent capture boundary.
Access requires a shared token supplied in the ``X-Internal-Token`` header,
which is configured server side and never exposed to the browser.
"""
from __future__ import annotations

import logging
import secrets
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Header, HTTPException, Response, status
from pydantic import BaseModel, Field

from app.config import get_settings
from app.write_gate import (
    DEFAULT_LEASE_SECONDS,
    MAX_LEASE_SECONDS,
    PauseTimeoutError,
    WritesPausedError,
    write_gate,
)

logger = logging.getLogger("demo_app.internal")

router = APIRouter(prefix="/internal", tags=["internal"], include_in_schema=False)


class PauseRequest(BaseModel):
    lease_seconds: int = Field(DEFAULT_LEASE_SECONDS, ge=1, le=MAX_LEASE_SECONDS)
    drain_timeout_seconds: float = Field(30.0, gt=0, le=300)
    reason: str | None = Field(None, max_length=200)


class PauseResponse(BaseModel):
    token: str
    lease_expires_at: datetime


class ResumeRequest(BaseModel):
    token: str = Field(..., min_length=1, max_length=200)


class GateStatusResponse(BaseModel):
    paused: bool
    in_flight_writes: int
    lease_expires_at: datetime | None
    paused_at: datetime | None
    reason: str | None


def _authorize(token: str | None) -> None:
    expected = get_settings().internal_api_token
    if not expected:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="internal coordination is not configured on this service",
        )
    if not token or not secrets.compare_digest(token, expected):
        logger.warning("Rejected internal coordination request with an invalid token")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid internal token"
        )


@router.post("/write-pause", response_model=PauseResponse)
def pause_writes(
    payload: PauseRequest,
    x_internal_token: Annotated[str | None, Header()] = None,
) -> PauseResponse:
    _authorize(x_internal_token)
    try:
        token, expires_at = write_gate.pause(
            lease_seconds=payload.lease_seconds,
            drain_timeout_seconds=payload.drain_timeout_seconds,
            reason=payload.reason,
        )
    except WritesPausedError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except PauseTimeoutError as exc:
        raise HTTPException(
            status_code=status.HTTP_504_GATEWAY_TIMEOUT, detail=str(exc)
        ) from exc
    return PauseResponse(token=token, lease_expires_at=expires_at)


@router.post(
    "/write-resume",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
)
def resume_writes(
    payload: ResumeRequest,
    x_internal_token: Annotated[str | None, Header()] = None,
) -> Response:
    _authorize(x_internal_token)
    if not write_gate.resume(payload.token):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="token does not match the active write pause",
        )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/write-pause", response_model=GateStatusResponse)
def gate_status(
    x_internal_token: Annotated[str | None, Header()] = None,
) -> GateStatusResponse:
    _authorize(x_internal_token)
    state = write_gate.status()
    return GateStatusResponse(
        paused=state.paused,
        in_flight_writes=state.in_flight_writes,
        lease_expires_at=state.lease_expires_at,
        paused_at=state.paused_at,
        reason=state.reason,
    )
