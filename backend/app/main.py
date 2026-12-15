"""RecoverabilityLab control plane API.

Manages registrations of protected applications and reports real
infrastructure health. This service is NOT the invoice application.
"""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api import api_router
from app.config import get_settings
from app.logging_config import configure_logging
from app.services.worker import runner

settings = get_settings()
configure_logging(settings.log_level)
logger = logging.getLogger("control_plane")

@asynccontextmanager
async def lifespan(_: FastAPI):
    """Start the backup worker and scheduler alongside the API.

    Startup also performs restart recovery, so jobs and backups left
    mid-flight by a previous process are marked INTERRUPTED/FAILED rather
    than silently appearing to still be running.
    """
    runner.start()
    try:
        yield
    finally:
        runner.stop()


app = FastAPI(
    lifespan=lifespan,
    title=settings.app_name,
    description=(
        "Control plane for registering protected applications and monitoring "
        "the recoverability lab infrastructure."
    ),
    version=settings.version,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=False,
    allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["*"],
)

app.include_router(api_router)


@app.get("/", include_in_schema=False)
def root() -> dict[str, str]:
    return {
        "service": "recoverabilitylab-control-plane",
        "version": settings.version,
        "api": "/api/v1",
        "docs": "/docs",
    }
