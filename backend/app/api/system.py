"""Health and infrastructure status endpoints."""
from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.config import get_allowed_health_check_urls, get_database_registry, get_settings, get_storage_registry
from app.db.session import engine, get_db
from app.schemas.system import HealthOut, ServiceDetail, SystemStatusOut
from app.services import applications as application_service
from app.services import probes

router = APIRouter(tags=["system"])


@router.get("/health", response_model=HealthOut)
def health() -> HealthOut:
    """Liveness of the control plane itself plus its own database."""
    settings = get_settings()
    control_db = probes.check_control_database(engine)
    checks = {"backend": "healthy", "control_database": control_db.status}
    overall = "healthy" if control_db.status == "healthy" else "degraded"
    return HealthOut(
        status=overall,
        service="recoverabilitylab-control-plane",
        version=settings.version,
        checked_at=datetime.now(timezone.utc),
        checks=checks,
    )


@router.get("/system/status", response_model=SystemStatusOut)
def system_status(db: Session = Depends(get_db)) -> SystemStatusOut:
    """Real infrastructure health across every Phase 1 service."""
    details: dict[str, ServiceDetail] = {
        "backend": ServiceDetail(status="healthy", detail="Control plane API is serving requests")
    }

    control_db = probes.check_control_database(engine)
    details["control_database"] = ServiceDetail(
        status=control_db.status, detail=control_db.detail, latency_ms=control_db.latency_ms
    )

    postgres = probes.check_postgres(get_database_registry()["demo_postgres"])
    details["postgresql"] = ServiceDetail(
        status=postgres.status, detail=postgres.detail, latency_ms=postgres.latency_ms
    )

    storage_conn = get_storage_registry()["demo_s3"]
    storage = probes.check_object_storage(storage_conn, storage_conn.default_bucket)
    details["object_storage"] = ServiceDetail(
        status=storage.status, detail=storage.detail, latency_ms=storage.latency_ms
    )

    demo = probes.check_http_health(
        get_allowed_health_check_urls()["demo_app_health"], name="demo_application"
    )
    details["demo_application"] = ServiceDetail(
        status=demo.status, detail=demo.detail, latency_ms=demo.latency_ms
    )

    services = {name: detail.status for name, detail in details.items()}
    statuses = list(services.values())
    if all(status == "healthy" for status in statuses):
        overall = "healthy"
    elif all(status != "healthy" for status in statuses):
        overall = "unhealthy"
    else:
        overall = "degraded"

    return SystemStatusOut(
        overall_status=overall,
        checked_at=datetime.now(timezone.utc),
        registered_applications=application_service.count_applications(db),
        services=services,
        details=details,
    )
