"""Model artifacts and the registry.

Loading a joblib file executes code during deserialisation. That is not a
theoretical concern, it is how pickle works, so the loader here will only
read artifacts that sit under the configured models directory and whose
recorded SHA-256 still matches. There is no code path from a request, a
form field or a config value to an arbitrary path on disk.

Activation is a separate, explicit act. Training a model does not activate
it, a better score does not activate it, and a model trained on unit-test
fixtures can never be activated at all.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import joblib
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ml.config import models_root
from app.ml.training import TrainingResult
from app.models import MLModel
from app.models.enums import (
    MODEL_ACTIVATABLE_STATUSES,
    MODEL_ACTIVE,
    MODEL_ARCHIVED,
    MODEL_ID_PREFIX,
    MODEL_ORIGIN_FIXTURE,
    MODEL_ORIGIN_RESEARCH,
    MODEL_READY,
)
from app.research.schema import FEATURE_SCHEMA_VERSION, schema_document

logger = logging.getLogger("control_plane.ml.registry")

# A model version becomes a directory name, so it is pattern-checked
# rather than sanitised: the pattern admits no separator, no leading dot
# and no "..", which means a traversal attempt is refused outright instead
# of quietly rewritten into something that looks acceptable.
VERSION_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,39}$")
NAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")

MODEL_FILE = "model.joblib"
ENSEMBLE_FILE = "uncertainty_ensemble.joblib"
METADATA_FILE = "metadata.json"
SCHEMA_FILE = "feature_schema.json"
EVALUATION_FILE = "evaluation.json"
CARD_FILE = "model_card.md"
ARTIFACT_FILES = (
    MODEL_FILE,
    ENSEMBLE_FILE,
    METADATA_FILE,
    SCHEMA_FILE,
    EVALUATION_FILE,
    CARD_FILE,
)


class RegistryError(RuntimeError):
    """Raised when an artifact cannot be written, read or trusted."""


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def resolve_model_dir(model_name: str, model_version: str) -> Path:
    """Directory for one model version, confined to the models root."""
    if not NAME_PATTERN.match(model_name):
        raise RegistryError(f"model name {model_name!r} must match {NAME_PATTERN.pattern}")
    if not VERSION_PATTERN.match(model_version):
        raise RegistryError(
            f"model version {model_version!r} must match {VERSION_PATTERN.pattern}"
        )
    return models_root() / f"{model_name}-{model_version}"


def next_version(session: Session, model_name: str) -> str:
    count = len(
        list(
            session.execute(
                select(MLModel.model_id).where(MLModel.model_name == model_name)
            ).scalars()
        )
    )
    return f"v{count + 1:03d}"


def _next_model_id(session: Session) -> str:
    count = len(list(session.execute(select(MLModel.model_id)).scalars()))
    return f"{MODEL_ID_PREFIX}{count + 1:04d}"


@dataclass
class ModelBundle:
    """What is loaded back for inference."""

    model_id: str
    model_version: str
    model_type: str
    feature_schema_version: str
    feature_columns: list[str]
    estimator: Any
    ensemble: Any | None
    distribution: Any
    metadata: dict[str, Any]

    @property
    def uncertainty_available(self) -> bool:
        return self.ensemble is not None


# ---------------------------------------------------------------------------
# Writing
# ---------------------------------------------------------------------------


def _model_card(record: MLModel, result: TrainingResult) -> str:
    report = result.report()
    test = report.get("test_metrics") or {}
    origin_note = (
        "**Trained on a unit-test fixture.** This model exists only to prove the "
        "pipeline runs. Its metrics are not research results and it cannot be "
        "activated."
        if record.origin == MODEL_ORIGIN_FIXTURE
        else "Trained on a research dataset built from executed backup and recovery "
        "verification outcomes."
    )
    lines = [
        f"# Model card: {record.model_name} {record.model_version}",
        "",
        origin_note,
        "",
        "## What it predicts",
        "",
        "The probability that a completed backup would fail to restore, estimated "
        "from metadata available before any restore is attempted. A probability is "
        "an estimate, not a verification result, and it never changes a backup's "
        "verification status.",
        "",
        "## Provenance",
        "",
        f"- Model type: `{record.model_type}`",
        f"- Dataset version: `{record.dataset_version}`",
        f"- Feature schema: `{record.feature_schema_version}`",
        f"- Random seed: `{record.random_seed}`",
        f"- Training rows: {record.training_sample_count} "
        f"({record.positive_sample_count} confirmed restore failures) across "
        f"{record.training_group_count} workload groups",
        f"- Calibration: `{record.calibration_method}`",
        f"- Uncertainty: `{record.uncertainty_method}`",
        "",
        "## Selection",
        "",
        result.selection_rationale,
        "",
        "## Held-out test performance",
        "",
    ]
    if test:
        classification = test.get("classification", {})
        ranking = test.get("ranking", {})
        calibration = test.get("calibration", {})
        lines += [
            f"- Samples: {test.get('sample_count')} "
            f"({test.get('positive_count')} unrecoverable)",
            f"- Recall: {classification.get('recall')}",
            f"- Precision: {classification.get('precision')}",
            f"- Average precision: {ranking.get('average_precision')}",
            f"- ROC-AUC: {ranking.get('roc_auc')}",
            f"- Brier score: {calibration.get('brier_score')}",
        ]
    else:
        lines.append("No test split was available, so no held-out score exists.")
    lines += [
        "",
        "## Limitations",
        "",
        "- Trained on synthetic workloads from one demonstration application.",
        "- Faults come from a fixed catalogue, so the failure modes are narrower "
        "than a real estate's.",
        "- The uncertainty score measures disagreement between models fitted on "
        "resampled workload groups. It is not a confidence interval, and low "
        "disagreement is not evidence that a prediction is correct.",
        "- Risk thresholds are development defaults until chosen from validation "
        "evidence.",
        "",
    ]
    if result.warnings:
        lines.append("## Warnings recorded at training time")
        lines.append("")
        lines += [f"- {warning}" for warning in result.warnings]
        lines.append("")
    return "\n".join(lines)


def save_model(
    session: Session,
    result: TrainingResult,
    *,
    model_version: str | None = None,
    notes: str | None = None,
) -> MLModel:
    """Write every artifact and register the model as READY.

    READY, never ACTIVE: a newly trained model is a candidate until a
    person activates it.
    """
    config = result.config
    model_name = config.model_name
    version = model_version or config.model_version or next_version(session, model_name)
    directory = resolve_model_dir(model_name, version)
    if directory.exists() and any(directory.iterdir()):
        raise RegistryError(
            f"model artifacts already exist at {directory}; choose a new version "
            "rather than overwriting a model that may have been evaluated"
        )
    directory.mkdir(parents=True, exist_ok=True)

    bundle = {
        "estimator": result.calibrated,
        "base_estimator": result.pipeline,
        "feature_columns": result.feature_columns,
        "feature_schema_version": FEATURE_SCHEMA_VERSION,
        "model_type": result.selected_type,
        "distribution": result.distribution,
        "calibration_method": result.calibration.method,
        "created_at": _utcnow().isoformat(),
    }
    joblib.dump(bundle, directory / MODEL_FILE)
    if result.ensemble is not None:
        joblib.dump(result.ensemble, directory / ENSEMBLE_FILE)

    report = result.report()
    (directory / EVALUATION_FILE).write_text(
        json.dumps(report, indent=2, default=str), encoding="utf-8"
    )
    (directory / SCHEMA_FILE).write_text(
        json.dumps(schema_document(), indent=2, default=str), encoding="utf-8"
    )

    checksum = _sha256(directory / MODEL_FILE)
    artifact_bytes = sum(
        (directory / name).stat().st_size
        for name in ARTIFACT_FILES
        if (directory / name).is_file()
    )

    train_counts = result.dataset.label_counts(result.dataset.split_ids("train"))
    origin = MODEL_ORIGIN_RESEARCH if result.is_research_model else MODEL_ORIGIN_FIXTURE

    record = MLModel(
        model_id=_next_model_id(session),
        model_name=model_name,
        model_type=result.selected_type,
        model_version=version,
        dataset_version=result.dataset.dataset_version,
        dataset_checksum=result.dataset.checksum,
        feature_schema_version=FEATURE_SCHEMA_VERSION,
        origin=origin,
        training_configuration=config.to_json(),
        software_versions=json.dumps(result.software_versions, sort_keys=True),
        random_seed=config.seed,
        training_sample_count=len(result.dataset.split_ids("train")),
        validation_sample_count=len(result.dataset.split_ids("validation")),
        test_sample_count=len(result.dataset.split_ids("test")),
        training_group_count=len(
            {result.dataset.groups[s] for s in result.dataset.split_ids("train")}
        ),
        positive_sample_count=train_counts[1],
        validation_metrics=json.dumps(result.validation_metrics.as_dict(), default=str),
        test_metrics=(
            json.dumps(result.test_metrics.as_dict(), default=str)
            if result.test_metrics
            else None
        ),
        calibration_metrics=json.dumps(result.calibration.as_dict(), default=str),
        uncertainty_metrics=json.dumps(
            {
                "configuration": result.uncertainty_notes,
                "profile": result.uncertainty_profile,
            },
            default=str,
        ),
        feature_importance=json.dumps(result.explanations.as_dict(), default=str),
        selection_rationale=result.selection_rationale,
        calibration_method=result.calibration.method,
        uncertainty_method=(
            result.ensemble.method if result.ensemble is not None else "NONE"
        ),
        artifact_location=directory.name,
        artifact_checksum=checksum,
        artifact_bytes=artifact_bytes,
        training_duration_seconds=round(result.training_seconds, 3),
        status=MODEL_READY,
        is_active=False,
        notes=notes,
    )
    session.add(record)
    session.commit()
    session.refresh(record)

    (directory / CARD_FILE).write_text(_model_card(record, result), encoding="utf-8")
    (directory / METADATA_FILE).write_text(
        json.dumps(
            {
                "model_id": record.model_id,
                "model_name": record.model_name,
                "model_version": record.model_version,
                "model_type": record.model_type,
                "origin": record.origin,
                "dataset_version": record.dataset_version,
                "dataset_checksum": record.dataset_checksum,
                "feature_schema_version": record.feature_schema_version,
                "feature_columns": result.feature_columns,
                "random_seed": record.random_seed,
                "calibration_method": record.calibration_method,
                "uncertainty_method": record.uncertainty_method,
                "software_versions": result.software_versions,
                "artifact_checksum": checksum,
                "created_at": record.created_at.isoformat()
                if record.created_at
                else _utcnow().isoformat(),
            },
            indent=2,
            default=str,
        ),
        encoding="utf-8",
    )

    logger.info(
        "Model registered",
        extra={
            "context": {
                "model_id": record.model_id,
                "model_type": record.model_type,
                "origin": record.origin,
                "dataset_version": record.dataset_version,
            }
        },
    )
    return record


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------


def artifact_path(record: MLModel, filename: str = MODEL_FILE) -> Path:
    """Resolve an artifact path and prove it stays under the models root.

    The record's location is a bare directory name written by this module,
    but it is read back from the database, so it is re-checked rather than
    trusted.
    """
    if filename not in ARTIFACT_FILES:
        raise RegistryError(f"{filename!r} is not a model artifact")
    root = models_root().resolve()
    candidate = (root / record.artifact_location / filename).resolve()
    if not candidate.is_relative_to(root):
        raise RegistryError(
            f"refusing to read {candidate}: model artifacts are loaded only from "
            f"{root}"
        )
    return candidate


def verify_artifact(record: MLModel) -> None:
    """Refuse an artifact whose bytes no longer match what was registered."""
    path = artifact_path(record)
    if not path.is_file():
        raise RegistryError(
            f"model {record.model_id} is registered but its artifact is missing "
            f"from {path}"
        )
    if record.artifact_checksum:
        actual = _sha256(path)
        if actual != record.artifact_checksum:
            raise RegistryError(
                f"model {record.model_id} failed its integrity check: the artifact "
                "on disk does not match the checksum recorded at training time. It "
                "will not be loaded."
            )


_CACHE: dict[str, tuple[str, ModelBundle]] = {}


def load_bundle(record: MLModel, *, use_cache: bool = True) -> ModelBundle:
    """Load a model artifact after verifying it.

    Cached by model id and checksum, so replacing the file on disk
    invalidates the cache rather than serving a stale model.
    """
    cache_key = record.model_id
    if use_cache:
        cached = _CACHE.get(cache_key)
        if cached and cached[0] == (record.artifact_checksum or ""):
            return cached[1]

    verify_artifact(record)
    payload = joblib.load(artifact_path(record))
    ensemble = None
    ensemble_path = artifact_path(record, ENSEMBLE_FILE)
    if ensemble_path.is_file():
        ensemble = joblib.load(ensemble_path)

    bundle = ModelBundle(
        model_id=record.model_id,
        model_version=f"{record.model_name}-{record.model_version}",
        model_type=payload.get("model_type", record.model_type),
        feature_schema_version=payload.get(
            "feature_schema_version", record.feature_schema_version
        ),
        feature_columns=list(payload.get("feature_columns", [])),
        estimator=payload["estimator"],
        ensemble=ensemble,
        distribution=payload.get("distribution"),
        metadata=payload,
    )
    if use_cache:
        _CACHE[cache_key] = (record.artifact_checksum or "", bundle)
    return bundle


def clear_cache() -> None:
    _CACHE.clear()


# ---------------------------------------------------------------------------
# Lifecycle
# ---------------------------------------------------------------------------


def active_model(session: Session) -> MLModel | None:
    return session.execute(
        select(MLModel).where(MLModel.is_active.is_(True)).limit(1)
    ).scalar_one_or_none()


def get_model(session: Session, model_id: str) -> MLModel | None:
    return session.get(MLModel, model_id)


def list_models(session: Session, *, limit: int = 50) -> list[MLModel]:
    return list(
        session.execute(
            select(MLModel).order_by(MLModel.created_at.desc()).limit(limit)
        ).scalars()
    )


def activate(session: Session, record: MLModel) -> MLModel:
    """Make one model the operational model. Explicit, and checked.

    Four things have to hold: the model came from research data, its
    status allows activation, its feature schema matches this build, and
    its artifact still matches its checksum. Each failure says which.
    """
    if record.origin != MODEL_ORIGIN_RESEARCH:
        raise RegistryError(
            f"model {record.model_id} was trained on a {record.origin.lower()} "
            "dataset and cannot be activated. Operational predictions must come "
            "from a model fitted on executed backup and recovery-verification "
            "outcomes."
        )
    if record.status not in MODEL_ACTIVATABLE_STATUSES:
        raise RegistryError(
            f"model {record.model_id} is {record.status} and cannot be activated"
        )
    if record.feature_schema_version != FEATURE_SCHEMA_VERSION:
        raise RegistryError(
            f"model {record.model_id} was trained under feature schema "
            f"{record.feature_schema_version} but this build produces "
            f"{FEATURE_SCHEMA_VERSION}. Retrain before activating."
        )
    verify_artifact(record)

    previous = active_model(session)
    if previous is not None and previous.model_id != record.model_id:
        previous.is_active = False
        previous.status = MODEL_ARCHIVED
    record.is_active = True
    record.status = MODEL_ACTIVE
    record.activated_at = _utcnow()
    session.commit()
    session.refresh(record)
    clear_cache()
    logger.info(
        "Model activated",
        extra={
            "context": {
                "model_id": record.model_id,
                "model_version": record.model_version,
                "replaced": previous.model_id if previous else None,
            }
        },
    )
    return record


def deactivate(session: Session, record: MLModel) -> MLModel:
    """Stand a model down. Inference then reports MODEL_UNAVAILABLE."""
    record.is_active = False
    record.status = MODEL_ARCHIVED
    session.commit()
    session.refresh(record)
    clear_cache()
    return record


__all__ = [
    "ARTIFACT_FILES",
    "CARD_FILE",
    "ENSEMBLE_FILE",
    "EVALUATION_FILE",
    "METADATA_FILE",
    "MODEL_FILE",
    "ModelBundle",
    "RegistryError",
    "SCHEMA_FILE",
    "activate",
    "active_model",
    "artifact_path",
    "clear_cache",
    "deactivate",
    "get_model",
    "list_models",
    "load_bundle",
    "next_version",
    "resolve_model_dir",
    "save_model",
    "verify_artifact",
]
