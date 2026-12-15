"""Application registration endpoints."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.schemas.application import (
    ApplicationCreate,
    ApplicationHealthResult,
    ApplicationOut,
    ApplicationUpdate,
    ConnectionOptions,
    ConnectionTestResult,
)
from app.services import applications as service

router = APIRouter(prefix="/applications", tags=["applications"])


@router.get("", response_model=list[ApplicationOut])
def list_applications(db: Session = Depends(get_db)) -> list[ApplicationOut]:
    return [service.to_out(app) for app in service.list_applications(db)]


@router.get("/connection-options", response_model=ConnectionOptions)
def connection_options() -> ConnectionOptions:
    """Connection references an operator may choose from.

    Only server-side configured development resources are offered; the API
    never accepts a raw connection URL or credential.
    """
    return ConnectionOptions(**service.connection_options())


@router.post("", response_model=ApplicationOut, status_code=status.HTTP_201_CREATED)
def create_application(payload: ApplicationCreate, db: Session = Depends(get_db)) -> ApplicationOut:
    try:
        application = service.create_application(db, payload)
    except service.DuplicateApplicationError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except service.ValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc
    return service.to_out(application)


def _require(db: Session, application_id: str):
    application = service.get_application(db, application_id)
    if application is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Application '{application_id}' is not registered",
        )
    return application


@router.get("/{application_id}", response_model=ApplicationOut)
def get_application(application_id: str, db: Session = Depends(get_db)) -> ApplicationOut:
    return service.to_out(_require(db, application_id))


@router.patch("/{application_id}", response_model=ApplicationOut)
def update_application(
    application_id: str, payload: ApplicationUpdate, db: Session = Depends(get_db)
) -> ApplicationOut:
    application = _require(db, application_id)
    try:
        application = service.update_application(db, application, payload)
    except service.ValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc
    return service.to_out(application)


@router.delete(
    "/{application_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
)
def delete_application(application_id: str, db: Session = Depends(get_db)) -> Response:
    """Delete the registration only. Company data is never touched."""
    try:
        service.delete_application(db, _require(db, application_id))
    except service.ApplicationInUseError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/{application_id}/test-connection", response_model=ConnectionTestResult)
def test_connection(application_id: str, db: Session = Depends(get_db)) -> ConnectionTestResult:
    return service.run_connection_tests(_require(db, application_id))


@router.get("/{application_id}/health", response_model=ApplicationHealthResult)
def application_health(application_id: str, db: Session = Depends(get_db)) -> ApplicationHealthResult:
    result = service.run_application_health(_require(db, application_id))
    return ApplicationHealthResult(**result.model_dump())
