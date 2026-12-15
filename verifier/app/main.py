"""Internal HTTP API of the verification worker.

This service is not public. Every endpoint requires a shared token, and the
whole router is hidden from the OpenAPI schema. The control plane is the only
intended caller: it creates a run, polls it, and persists the result.

Splitting verification into its own service is a security decision, not an
architectural flourish. It is what lets the process that restores untrusted
backup data hold no production credentials at all.
"""
from __future__ import annotations

import logging
import os
import secrets
import threading
from contextlib import asynccontextmanager

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, status
from pydantic import BaseModel, Field

from app import object_restore, pg_restore
from app.config import get_settings
from app.logging_config import configure_logging
from app.orchestrator import RunState, VerificationRequest, execute
from app.registry import RunRegistry

logger = logging.getLogger("rlab.verifier")
registry = RunRegistry(max_concurrent=get_settings().max_concurrent_runs)


class StartVerification(BaseModel):
    """Everything the worker needs. Note what is absent: no credentials.

    The caller names a backup package; the worker reaches it with its own
    read-only identity. A compromised control plane cannot use this endpoint
    to make the verifier read something it is not already allowed to read.
    """

    verification_id: str = Field(min_length=1, max_length=64)
    backup_id: str = Field(min_length=1, max_length=64)
    application_id: str = Field(min_length=1, max_length=64)
    repository_bucket: str = Field(min_length=1, max_length=200)
    repository_prefix: str = Field(min_length=1, max_length=500)
    database_sha256: str | None = Field(default=None, max_length=64)
    file_count: int | None = Field(default=None, ge=0)


def require_token(x_internal_token: str | None = Header(default=None)) -> None:
    configured = get_settings().verifier_internal_token
    if not configured:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="verification worker is not configured with an internal token",
        )
    # Constant-time comparison: a timing side channel on a shared secret is
    # cheap to avoid and awkward to notice.
    if not x_internal_token or not secrets.compare_digest(x_internal_token, configured):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid internal token"
        )


@asynccontextmanager
async def lifespan(_: FastAPI):
    settings = get_settings()
    configure_logging(settings.log_level)
    os.makedirs(settings.verifier_work_dir, exist_ok=True)
    if not settings.verifier_internal_token:
        # Logged loudly rather than silently tolerated: without a token every
        # request is rejected, so the service would be inert.
        logger.error("No internal token configured; the worker will reject every request.")
    logger.info("Verification worker started", extra={"context": {"version": settings.version}})
    yield
    logger.info("Verification worker stopping")


app = FastAPI(
    title="RecoverabilityLab Verification Worker",
    version=get_settings().version,
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)

router = APIRouter(prefix="/internal", include_in_schema=False)


@app.get("/health", include_in_schema=False)
def health() -> dict[str, object]:
    """Unauthenticated liveness only.

    This reports whether *this process* is up, and deliberately reveals
    nothing about the recovery environment or any run, so it is safe to
    expose to a container healthcheck.
    """
    return {"status": "ok", "service": "verifier", "active_runs": registry.active_count()}


@router.get("/readiness", dependencies=[Depends(require_token)])
def readiness() -> dict[str, object]:
    """Whether the isolated recovery environment can actually be used.

    The control plane calls this before queueing work, so that an unavailable
    lab is reported as an unavailable lab rather than discovered mid-run and
    mistaken for a bad backup.
    """
    database_ready = pg_restore.recovery_database_reachable()
    storage_ready = object_restore.recovery_storage_reachable()
    return {
        "ready": bool(database_ready and storage_ready),
        "recovery_database": "reachable" if database_ready else "unreachable",
        "recovery_storage": "reachable" if storage_ready else "unreachable",
        "active_runs": registry.active_count(),
        "capacity_available": not registry.at_capacity(),
    }


@router.post(
    "/verifications",
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(require_token)],
)
def start_verification(payload: StartVerification) -> dict[str, object]:
    state = RunState(
        request=VerificationRequest(
            verification_id=payload.verification_id,
            backup_id=payload.backup_id,
            application_id=payload.application_id,
            repository_bucket=payload.repository_bucket,
            repository_prefix=payload.repository_prefix,
            database_sha256=payload.database_sha256,
            file_count=payload.file_count,
        )
    )

    existing = registry.get(payload.verification_id)
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"verification {payload.verification_id} already exists",
        )
    if not registry.register(state):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "the verification worker is already running a verification; "
                "the recovery environment serves one run at a time"
            ),
        )

    def _run() -> None:
        try:
            execute(state)
        finally:
            registry.retire(payload.verification_id)

    thread = threading.Thread(
        target=_run, name=f"verify-{payload.verification_id}", daemon=True
    )
    registry.attach_thread(payload.verification_id, thread)
    thread.start()
    logger.info(
        "Verification accepted",
        extra={
            "context": {
                "verification_id": payload.verification_id,
                "backup_id": payload.backup_id,
            }
        },
    )
    return {"verification_id": payload.verification_id, "status": state.status}


@router.get("/verifications/{verification_id}", dependencies=[Depends(require_token)])
def get_verification(verification_id: str) -> dict[str, object]:
    state = registry.get(verification_id)
    if state is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="unknown verification"
        )
    return state.snapshot()


app.include_router(router)
