"""Risk-prediction endpoints.

There is deliberately no training endpoint. Training reads a research
dataset, runs for minutes and writes artifacts that are later executed on
load, so it is a CLI operation run by an operator inside the backend
container, not something an HTTP caller can start.

Activation is exposed, because choosing the operational model is a
decision a person makes in the UI. It names a registered model by its
identifier; there is no way to point it at a file.

None of these endpoints change a backup, a verification or an artifact.
A prediction is advisory, and a LOW predicted risk never marks anything
verified.
"""
from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, Path, Query, status
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.ml import service as ml_service
from app.ml.service import MLServiceError
from app.models import Backup
from app.schemas.ml import (
    BackupPredictionsOut,
    MLStatusOut,
    ModelComparisonOut,
    ModelDetailOut,
    ModelListOut,
    ModelMetricsOut,
    PredictionFeedOut,
    PredictionOut,
)

logger = logging.getLogger("control_plane.api.ml")

router = APIRouter(prefix="/ml", tags=["ml"])
backup_ml_router = APIRouter(prefix="/backups", tags=["ml"])


@router.get("/status", response_model=MLStatusOut)
def get_status(session: Session = Depends(get_db)) -> MLStatusOut:
    """Whether a risk prediction can be made at all, and by which model."""
    return MLStatusOut.model_validate(ml_service.status(session))


@router.get("/models", response_model=ModelListOut)
def list_models(
    limit: int = Query(default=50, ge=1, le=200),
    session: Session = Depends(get_db),
) -> ModelListOut:
    models = ml_service.list_models(session, limit=limit)
    return ModelListOut.model_validate({"models": models, "count": len(models)})


@router.get("/models/compare", response_model=ModelComparisonOut)
def compare_models(
    limit: int = Query(default=20, ge=1, le=200),
    session: Session = Depends(get_db),
) -> ModelComparisonOut:
    """Registered models side by side, ranked by average precision."""
    return ModelComparisonOut.model_validate(
        ml_service.compare_models(session, limit=limit)
    )


@router.get("/models/{model_id}", response_model=ModelDetailOut)
def get_model(
    model_id: str = Path(..., min_length=1, max_length=64),
    session: Session = Depends(get_db),
) -> ModelDetailOut:
    try:
        record = ml_service.get_model_or_error(session, model_id)
    except MLServiceError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    return ModelDetailOut.model_validate(ml_service.model_detail(record))


@router.get("/models/{model_id}/metrics", response_model=ModelMetricsOut)
def get_model_metrics(
    model_id: str = Path(..., min_length=1, max_length=64),
    session: Session = Depends(get_db),
) -> ModelMetricsOut:
    try:
        record = ml_service.get_model_or_error(session, model_id)
    except MLServiceError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    return ModelMetricsOut.model_validate(ml_service.model_metrics(record))


@router.post("/models/{model_id}/activate", response_model=ModelDetailOut)
def activate_model(
    model_id: str = Path(..., min_length=1, max_length=64),
    session: Session = Depends(get_db),
) -> ModelDetailOut:
    """Make one registered model operational.

    Refused with 409 for a fixture-trained model, an incompatible feature
    schema, or an artifact whose checksum no longer matches.
    """
    try:
        ml_service.get_model_or_error(session, model_id)
    except MLServiceError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    try:
        detail = ml_service.activate_model(session, model_id)
    except MLServiceError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    return ModelDetailOut.model_validate(detail)


@router.post("/models/{model_id}/deactivate", response_model=ModelDetailOut)
def deactivate_model(
    model_id: str = Path(..., min_length=1, max_length=64),
    session: Session = Depends(get_db),
) -> ModelDetailOut:
    """Stand the operational model down. Predictions then report unavailable."""
    try:
        ml_service.get_model_or_error(session, model_id)
    except MLServiceError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    try:
        detail = ml_service.deactivate_model(session, model_id)
    except MLServiceError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    return ModelDetailOut.model_validate(detail)


@router.get("/predictions", response_model=PredictionFeedOut)
def list_predictions(
    limit: int = Query(default=50, ge=1, le=200),
    application_id: str | None = Query(default=None, max_length=64),
    risk: str | None = Query(default=None, max_length=16),
    session: Session = Depends(get_db),
) -> PredictionFeedOut:
    try:
        payload = ml_service.prediction_feed(
            session, limit=limit, application_id=application_id, risk=risk
        )
    except MLServiceError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
    return PredictionFeedOut.model_validate(payload)


def _require_backup(session: Session, backup_id: str) -> Backup:
    backup = session.get(Backup, backup_id)
    if backup is None:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND, f"backup {backup_id} was not found"
        )
    return backup


@backup_ml_router.post("/{backup_id}/predict", response_model=PredictionOut)
def predict_backup(
    backup_id: str = Path(..., min_length=1, max_length=64),
    session: Session = Depends(get_db),
) -> PredictionOut:
    """Estimate restore-failure risk for one backup.

    Always 200 when the backup exists. An unavailable prediction is a
    status on the body, not an error, because "we cannot estimate this"
    is a real answer and the caller should show it rather than a number.
    """
    backup = _require_backup(session, backup_id)
    return PredictionOut.model_validate(ml_service.predict_backup(session, backup))


@backup_ml_router.get("/{backup_id}/predictions", response_model=BackupPredictionsOut)
def get_backup_predictions(
    backup_id: str = Path(..., min_length=1, max_length=64),
    limit: int = Query(default=20, ge=1, le=100),
    session: Session = Depends(get_db),
) -> BackupPredictionsOut:
    _require_backup(session, backup_id)
    return BackupPredictionsOut.model_validate(
        ml_service.backup_predictions(session, backup_id, limit=limit)
    )


__all__ = ["backup_ml_router", "router"]
