"""Research dataset-generation endpoints.

Read endpoints are open, like the rest of the control plane API, so the
frontend can monitor a run. Every endpoint that *changes* something requires
the research internal token, which only the research runner holds, and all
of them refuse outright unless research mode is explicitly enabled.

The dataset download endpoint takes a filename from a fixed allowlist, never
a path. There is no way to express ``../`` through it, and the one place a
caller-supplied string reaches the filesystem -- the dataset version -- is
pattern-checked in :mod:`app.research.export`.
"""
from __future__ import annotations

import json
import logging
import secrets
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, Depends, Header, HTTPException, Query, status
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from rlab_shared.research_config import estimate_storage_mb, parse_config, plan_scenarios

from app.config import get_settings
from app.db.session import get_db
from app.models import (
    Application,
    Backup,
    DatasetVersion,
    FeatureSnapshot,
    ResearchRun,
    ResearchScenario,
)
from app.models.enums import (
    EXCLUDE_NO_VERIFICATION,
    RESEARCH_BACKUP_ID_PREFIX,
    RESEARCH_SCENARIO_COMPLETED,
    RESEARCH_SCENARIO_VERIFYING,
)
from app.research import export as export_service
from app.research import fixtures as fixture_service
from app.research import features as feature_service
from app.research import inspection as inspection_service
from app.research import labeling, service
from app.research.schema import (
    FEATURE_SCHEMA_VERSION,
    OUTCOME_COLUMNS,
    PROVENANCE_COLUMNS,
    GROUP_COLUMN,
    TARGET_COLUMN,
    policy_names,
    predictor_names,
    schema_document,
)
from app.schemas.research import (
    DatasetExportRequest,
    FixtureBuildRequest,
    FixtureBuildResponse,
    FixtureCleanupResponse,
    DatasetQualityOut,
    DatasetVersionOut,
    FeatureSchemaOut,
    ResearchRunCreate,
    ResearchRunOut,
    ResearchScenarioOut,
    ResearchStatusOut,
    RunFinishRequest,
    ScenarioUpdate,
    ScenarioVerifyRequest,
    ScenarioVerifyResponse,
)
from app.services import verification as verification_service

logger = logging.getLogger("control_plane.api.research")

router = APIRouter(prefix="/research", tags=["research"])

# Files a dataset export produces. Nothing outside this list can be fetched.
DOWNLOADABLE_FILES = (
    "features.csv",
    "features.jsonl",
    "outcomes.csv",
    "provenance.jsonl",
    "excluded_cases.csv",
    "deterministic_rules.csv",
    "train.csv",
    "validation.csv",
    "test.csv",
    "holdout.csv",
    "schema.json",
    "split_manifest.json",
    "dataset_report.json",
    "dataset_card.md",
)

MEDIA_TYPES = {
    ".csv": "text/csv; charset=utf-8",
    ".jsonl": "application/x-ndjson; charset=utf-8",
    ".json": "application/json",
    ".md": "text/markdown; charset=utf-8",
}


# ---------------------------------------------------------------------------
# Guards
# ---------------------------------------------------------------------------


def require_research_enabled() -> None:
    try:
        service.assert_research_enabled()
    except service.ResearchDisabledError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=str(exc)
        ) from exc


def require_token(x_internal_token: str | None = Header(default=None)) -> None:
    """Authorise a research mutation.

    Refuses when no token is configured, so a deployment cannot accidentally
    leave fault injection and dataset generation open.
    """
    require_research_enabled()
    configured = get_settings().research_internal_token
    if not configured:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=(
                "no research internal token is configured; research mutations are "
                "refused rather than left unauthenticated"
            ),
        )
    if not x_internal_token or not secrets.compare_digest(x_internal_token, configured):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="a valid X-Internal-Token header is required",
        )


def _run_or_404(db: Session, run_id: str) -> ResearchRun:
    run = service.get_run(db, run_id)
    if run is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Research run '{run_id}' does not exist",
        )
    return run


def _scenario_or_404(db: Session, scenario_id: str) -> ResearchScenario:
    scenario = service.get_scenario(db, scenario_id)
    if scenario is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Research scenario '{scenario_id}' does not exist",
        )
    return scenario


def _dataset_or_404(db: Session, dataset_id: str) -> DatasetVersion:
    dataset = service.get_dataset(db, dataset_id)
    if dataset is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Dataset '{dataset_id}' does not exist",
        )
    return dataset


# ---------------------------------------------------------------------------
# Serialisation
# ---------------------------------------------------------------------------


def _scenario_out(scenario: ResearchScenario) -> ResearchScenarioOut:
    return ResearchScenarioOut(
        scenario_id=scenario.scenario_id,
        research_run_id=scenario.research_run_id,
        sequence=scenario.sequence,
        workload_group_id=scenario.workload_group_id,
        workload_profile=scenario.workload_profile,
        scenario_type=scenario.scenario_type,
        fault_severity=scenario.fault_severity,
        generation_seed=scenario.generation_seed,
        application_id=scenario.application_id,
        backup_id=scenario.backup_id,
        verification_id=scenario.verification_id,
        expected_outcome=scenario.expected_outcome,
        actual_outcome=scenario.actual_outcome,
        outcome_matched_expectation=scenario.outcome_matched_expectation,
        status=scenario.status,
        exclusion_reason=scenario.exclusion_reason,
        error_message=scenario.error_message,
        created_at=scenario.created_at,
        started_at=scenario.started_at,
        completed_at=scenario.completed_at,
        included_in_dataset=(
            scenario.status == RESEARCH_SCENARIO_COMPLETED
            and scenario.exclusion_reason is None
            and scenario.backup_id is not None
        ),
    )


def _run_out(db: Session, run: ResearchRun) -> ResearchRunOut:
    configuration = service.configuration_of(run)
    estimate: float | None = None
    try:
        estimate = estimate_storage_mb(plan_scenarios(parse_config(configuration)))
    except Exception:  # noqa: BLE001 - an estimate is optional, never fatal
        estimate = None
    progress = service.run_progress(db, run)
    return ResearchRunOut(
        research_run_id=run.research_run_id,
        name=run.name,
        config_name=run.config_name,
        seed=run.seed,
        status=run.status,
        stage=run.stage,
        total_scenarios=run.total_scenarios,
        completed_scenarios=run.completed_scenarios,
        excluded_scenarios=run.excluded_scenarios,
        error_count=run.error_count,
        generated_bytes=run.generated_bytes,
        started_at=run.started_at,
        completed_at=run.completed_at,
        duration_seconds=run.duration_seconds,
        created_at=run.created_at,
        error_message=run.error_message,
        configuration=configuration,
        scenarios_by_status=progress["scenarios_by_status"],
        finished_scenarios=progress["finished_scenarios"],
        progress_ratio=progress["progress_ratio"],
        estimated_storage_mb=estimate,
    )


def _dataset_out(dataset: DatasetVersion) -> DatasetVersionOut:
    try:
        runs = json.loads(dataset.source_research_runs)
    except (TypeError, ValueError):  # pragma: no cover - written as JSON
        runs = []
    directory = Path(get_settings().research_data_dir) / dataset.export_location
    available = [name for name in DOWNLOADABLE_FILES if (directory / name).is_file()]
    return DatasetVersionOut(
        dataset_id=dataset.dataset_id,
        dataset_name=dataset.dataset_name,
        dataset_version=dataset.dataset_version,
        feature_schema_version=dataset.feature_schema_version,
        source_research_runs=runs,
        row_count=dataset.row_count,
        excluded_row_count=dataset.excluded_row_count,
        healthy_count=dataset.healthy_count,
        failed_count=dataset.failed_count,
        feature_count=dataset.feature_count,
        group_count=dataset.group_count,
        export_location=dataset.export_location,
        checksum=dataset.checksum,
        split_seed=dataset.split_seed,
        train_count=dataset.train_count,
        validation_count=dataset.validation_count,
        test_count=dataset.test_count,
        holdout_count=dataset.holdout_count,
        quality_status=dataset.quality_status,
        created_at=dataset.created_at,
        available_files=available,
    )


# ---------------------------------------------------------------------------
# Status and schema
# ---------------------------------------------------------------------------


@router.get("/status", response_model=ResearchStatusOut)
def research_status() -> ResearchStatusOut:
    """Whether research operations are available, and why not when they are not."""
    settings = get_settings()
    enabled = settings.research_mode_enabled
    has_token = bool(settings.research_internal_token)
    if not enabled:
        reason = (
            "Research mode is disabled. Set RESEARCH_MODE_ENABLED=true and start "
            "the research compose profile to enable dataset generation."
        )
    elif not has_token:
        reason = (
            "Research mode is on but no research internal token is configured, so "
            "generation endpoints are refused."
        )
    else:
        reason = "Research mode is enabled."
    return ResearchStatusOut(
        research_mode_enabled=enabled,
        generation_available=enabled and has_token,
        reason=reason,
        max_scenarios_per_run=settings.research_max_scenarios_per_run,
        max_storage_mb=settings.research_max_storage_mb,
        max_duration_minutes=settings.research_max_duration_minutes,
        feature_schema_version=FEATURE_SCHEMA_VERSION,
    )


@router.get("/feature-schema", response_model=FeatureSchemaOut)
def feature_schema() -> FeatureSchemaOut:
    """The feature contract shared by dataset generation and future inference."""
    return FeatureSchemaOut(
        feature_schema_version=FEATURE_SCHEMA_VERSION,
        target_column=TARGET_COLUMN,
        group_column=GROUP_COLUMN,
        approved_predictor_columns=predictor_names(),
        policy_columns=policy_names(),
        outcome_columns=list(OUTCOME_COLUMNS),
        provenance_columns=list(PROVENANCE_COLUMNS),
        document=schema_document(),
    )


# ---------------------------------------------------------------------------
# Runs
# ---------------------------------------------------------------------------


@router.post(
    "/runs",
    response_model=ResearchRunOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_token)],
)
def create_run(payload: ResearchRunCreate, db: Session = Depends(get_db)) -> ResearchRunOut:
    """Create a run and materialise its scenario plan. Generates nothing."""
    try:
        run = service.create_run(db, payload.configuration)
    except service.ResearchConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except service.ResearchRequestError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc
    if payload.start_immediately:
        run = service.start_run(db, run)
    return _run_out(db, run)


@router.get("/runs", response_model=list[ResearchRunOut])
def list_runs(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
) -> list[ResearchRunOut]:
    return [_run_out(db, run) for run in service.list_runs(db, limit=limit, offset=offset)]


@router.get("/runs/{run_id}", response_model=ResearchRunOut)
def get_run(run_id: str, db: Session = Depends(get_db)) -> ResearchRunOut:
    return _run_out(db, _run_or_404(db, run_id))


@router.get("/runs/{run_id}/scenarios", response_model=list[ResearchScenarioOut])
def list_scenarios(
    run_id: str,
    scenario_status: str | None = Query(default=None, alias="status"),
    limit: int = Query(default=500, ge=1, le=2000),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
) -> list[ResearchScenarioOut]:
    _run_or_404(db, run_id)
    return [
        _scenario_out(scenario)
        for scenario in service.list_scenarios(
            db, run_id, status=scenario_status, limit=limit, offset=offset
        )
    ]


@router.post(
    "/runs/{run_id}/start",
    response_model=ResearchRunOut,
    dependencies=[Depends(require_token)],
)
def start_run(run_id: str, db: Session = Depends(get_db)) -> ResearchRunOut:
    try:
        run = service.start_run(db, _run_or_404(db, run_id))
    except service.ResearchRequestError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return _run_out(db, run)


@router.post(
    "/runs/{run_id}/resume",
    response_model=ResearchRunOut,
    dependencies=[Depends(require_token)],
)
def resume_run(run_id: str, db: Session = Depends(get_db)) -> ResearchRunOut:
    try:
        run = service.resume_run(db, _run_or_404(db, run_id))
    except service.ResearchRequestError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return _run_out(db, run)


@router.post(
    "/runs/{run_id}/cancel",
    response_model=ResearchRunOut,
    dependencies=[Depends(require_token)],
)
def cancel_run(run_id: str, db: Session = Depends(get_db)) -> ResearchRunOut:
    return _run_out(db, service.cancel_run(db, _run_or_404(db, run_id)))


@router.post(
    "/runs/{run_id}/finish",
    response_model=ResearchRunOut,
    dependencies=[Depends(require_token)],
)
def finish_run(
    run_id: str, payload: RunFinishRequest, db: Session = Depends(get_db)
) -> ResearchRunOut:
    run = service.finish_run(
        db,
        _run_or_404(db, run_id),
        status=payload.status,
        error_message=payload.error_message,
        generated_bytes=payload.generated_bytes,
    )
    return _run_out(db, run)


# ---------------------------------------------------------------------------
# Scenarios
# ---------------------------------------------------------------------------


@router.patch(
    "/scenarios/{scenario_id}",
    response_model=ResearchScenarioOut,
    dependencies=[Depends(require_token)],
)
def update_scenario(
    scenario_id: str, payload: ScenarioUpdate, db: Session = Depends(get_db)
) -> ResearchScenarioOut:
    scenario = _scenario_or_404(db, scenario_id)
    changes = payload.model_dump(exclude_unset=True, exclude={"started"})
    if payload.started and scenario.started_at is None:
        changes["started_at"] = datetime.now(timezone.utc)
    try:
        scenario = service.update_scenario(db, scenario, **changes)
    except service.ResearchRequestError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc
    return _scenario_out(scenario)


@router.post(
    "/scenarios/{scenario_id}/verify",
    response_model=ScenarioVerifyResponse,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(require_token)],
)
def verify_scenario_backup(
    scenario_id: str, payload: ScenarioVerifyRequest, db: Session = Depends(get_db)
) -> ScenarioVerifyResponse:
    """Freeze the feature snapshot, then request the verification.

    These two steps are one endpoint on purpose. If a caller could do them
    separately, the snapshot could be taken after the run started and the
    features could carry information about the outcome. Here the ordering is
    structural: the snapshot is committed before the verification is
    requested, and labelling checks the timestamps again before the row is
    admitted to the dataset.
    """
    scenario = _scenario_or_404(db, scenario_id)
    backup = db.get(Backup, payload.backup_id)
    if backup is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Backup '{payload.backup_id}' does not exist",
        )

    try:
        verification_service.assert_eligible(backup)
    except verification_service.BackupNotEligibleError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc

    # 1. Inspect the package and freeze the features, before anything runs.
    try:
        inspected = inspection_service.inspect_package(backup)
    except Exception as exc:  # noqa: BLE001 - storage trouble must not be a finding
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"the backup repository could not be inspected: {type(exc).__name__}",
        ) from exc

    findings = feature_service.deterministic_findings(**inspected.as_findings_input())
    snapshot = feature_service.capture_snapshot(
        db,
        backup,
        verification_id=None,
        scenario_id=scenario.scenario_id,
        manifest=inspected.manifest,
        findings=findings,
    )

    # 2. Only now request the verification.
    try:
        run, job = verification_service.request_verification(db, backup)
    except verification_service.VerificationConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except verification_service.VerificationRequestError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc

    # 3. Bind the snapshot to the run it was captured for.
    snapshot.verification_id = run.verification_id
    scenario.backup_id = backup.backup_id
    scenario.application_id = backup.application_id
    scenario.verification_id = run.verification_id
    scenario.status = RESEARCH_SCENARIO_VERIFYING
    db.commit()
    db.refresh(snapshot)

    return ScenarioVerifyResponse(
        scenario_id=scenario.scenario_id,
        backup_id=backup.backup_id,
        verification_id=run.verification_id,
        job_id=job.job_id,
        snapshot_id=snapshot.id,
        feature_schema_version=snapshot.feature_schema_version,
        features_captured_at=snapshot.captured_at,
        deterministic_findings={
            key: value for key, value in findings.items() if key != "detail"
        },
    )


@router.post(
    "/scenarios/{scenario_id}/record-outcome",
    response_model=ResearchScenarioOut,
    dependencies=[Depends(require_token)],
)
def record_outcome(scenario_id: str, db: Session = Depends(get_db)) -> ResearchScenarioOut:
    """Copy the verification's real result onto the scenario.

    The expectation is never consulted. If the observed outcome disagrees
    with it, both are kept and the mismatch is counted in the dataset
    quality report.
    """
    scenario = _scenario_or_404(db, scenario_id)
    if not scenario.verification_id:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="this scenario has no verification to read an outcome from",
        )
    run = verification_service.get_run(db, scenario.verification_id)
    if run is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Verification '{scenario.verification_id}' does not exist",
        )
    labeling.record_scenario_outcome(db, scenario, run)

    backup = db.get(Backup, scenario.backup_id) if scenario.backup_id else None
    decision = labeling.decide(db, backup) if backup is not None else None
    scenario.exclusion_reason = (
        None if decision and decision.included else (
            decision.exclusion_reason if decision else EXCLUDE_NO_VERIFICATION
        )
    )
    scenario.status = RESEARCH_SCENARIO_COMPLETED
    scenario.completed_at = scenario.completed_at or datetime.now(timezone.utc)
    db.commit()
    db.refresh(scenario)
    service.refresh_counters(db, scenario.research_run_id)
    return _scenario_out(scenario)


# ---------------------------------------------------------------------------
# Datasets
# ---------------------------------------------------------------------------


@router.post(
    "/datasets",
    response_model=DatasetVersionOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_token)],
)
def export_dataset(
    payload: DatasetExportRequest, db: Session = Depends(get_db)
) -> DatasetVersionOut:
    try:
        record = export_service.export_dataset(
            db,
            dataset_version=payload.dataset_version,
            run_ids=payload.research_run_ids,
            split_seed=payload.split_seed,
            holdout_scenario_types=payload.holdout_scenario_types,
            holdout_workload_profiles=payload.holdout_workload_profiles,
            overwrite=payload.overwrite,
        )
    except export_service.ExportError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc
    return _dataset_out(record)


@router.get("/datasets", response_model=list[DatasetVersionOut])
def list_datasets(
    limit: int = Query(default=50, ge=1, le=200), db: Session = Depends(get_db)
) -> list[DatasetVersionOut]:
    return [_dataset_out(dataset) for dataset in service.list_datasets(db, limit=limit)]


@router.get("/datasets/{dataset_id}", response_model=DatasetVersionOut)
def get_dataset(dataset_id: str, db: Session = Depends(get_db)) -> DatasetVersionOut:
    return _dataset_out(_dataset_or_404(db, dataset_id))


@router.get("/datasets/{dataset_id}/quality", response_model=DatasetQualityOut)
def dataset_quality(dataset_id: str, db: Session = Depends(get_db)) -> DatasetQualityOut:
    dataset = _dataset_or_404(db, dataset_id)
    try:
        report = json.loads(dataset.quality_report) if dataset.quality_report else {}
    except (TypeError, ValueError):  # pragma: no cover - written as JSON
        report = {}
    return DatasetQualityOut(
        dataset_id=dataset.dataset_id,
        dataset_version=dataset.dataset_version,
        quality_status=dataset.quality_status,
        report=report,
    )


@router.get("/datasets/{dataset_id}/download")
def download_dataset_file(
    dataset_id: str,
    filename: str = Query(default="features.csv"),
    db: Session = Depends(get_db),
) -> FileResponse:
    """Serve one exported file, chosen from a fixed allowlist.

    The caller supplies a name, not a path, and the name must be one this
    exporter writes. There is no code path from a request to an arbitrary
    file on disk.
    """
    dataset = _dataset_or_404(db, dataset_id)
    if filename not in DOWNLOADABLE_FILES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"'{filename}' is not an exported dataset file; choose one of "
            f"{list(DOWNLOADABLE_FILES)}",
        )
    path = Path(get_settings().research_data_dir) / dataset.export_location / filename
    if not path.is_file():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"'{filename}' was not produced for dataset {dataset.dataset_version}",
        )
    return FileResponse(
        path,
        media_type=MEDIA_TYPES.get(path.suffix, "application/octet-stream"),
        filename=f"{dataset.dataset_version}-{filename}",
    )


# ---------------------------------------------------------------------------
# Research fixtures
# ---------------------------------------------------------------------------


@router.post(
    "/scenarios/{scenario_id}/fixture",
    response_model=FixtureBuildResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_token)],
)
def build_fixture(
    scenario_id: str, payload: FixtureBuildRequest, db: Session = Depends(get_db)
) -> FixtureBuildResponse:
    """Derive a disposable fixture from one or two real backup packages.

    This lives in the control plane rather than the research runner because
    the control plane already holds the backup repository credentials. The
    runner has none, which is what keeps fault injection away from anything
    it does not own.
    """
    scenario = _scenario_or_404(db, scenario_id)
    source_backup = db.get(Backup, payload.source_backup_id)
    if source_backup is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Backup '{payload.source_backup_id}' does not exist",
        )
    application = db.get(Application, source_backup.application_id)
    if application is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="the source backup's application is no longer registered",
        )

    try:
        source = fixture_service.load_source(source_backup)
        if payload.kind == "CORRUPTED_BACKUP_ARTIFACT":
            built = fixture_service.build_corrupted_fixture(
                db,
                scenario_id=scenario.scenario_id,
                source=source,
                application=application,
                severity=payload.severity,
                seed=payload.seed,
            )
        elif payload.kind == "TEMPORAL_MISMATCH":
            if not payload.older_backup_id:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail="TEMPORAL_MISMATCH needs 'older_backup_id' as well",
                )
            older_backup = db.get(Backup, payload.older_backup_id)
            if older_backup is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=f"Backup '{payload.older_backup_id}' does not exist",
                )
            built = fixture_service.build_temporal_fixture(
                db,
                scenario_id=scenario.scenario_id,
                newer=source,
                older=fixture_service.load_source(older_backup),
                application=application,
            )
        else:
            built = fixture_service.build_environment_fault_fixture(
                db,
                scenario_id=scenario.scenario_id,
                source=source,
                application=application,
            )
    except fixture_service.FixtureError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc

    scenario.backup_id = built.backup_id
    scenario.application_id = application.application_id
    db.commit()

    return FixtureBuildResponse(
        scenario_id=scenario.scenario_id,
        backup_id=built.backup_id,
        repository_prefix=built.prefix,
        objects_written=built.objects_written,
        bytes_written=built.bytes_written,
        description=built.description,
    )


@router.post(
    "/runs/{run_id}/cleanup-fixtures",
    response_model=FixtureCleanupResponse,
    dependencies=[Depends(require_token)],
)
def cleanup_fixtures(run_id: str, db: Session = Depends(get_db)) -> FixtureCleanupResponse:
    """Remove the disposable fixtures a run created, and nothing else.

    Only backups carrying the research fixture id prefix are considered, and
    only objects under that backup's own research prefix are deleted. A real
    recovery point cannot be reached from here even if a scenario recorded
    one.
    """
    _run_or_404(db, run_id)
    objects_removed = 0
    records_removed = 0
    fixtures = 0

    for scenario in service.list_scenarios(db, run_id, limit=2000):
        backup_id = scenario.backup_id
        if not backup_id or not backup_id.startswith(RESEARCH_BACKUP_ID_PREFIX):
            continue
        backup = db.get(Backup, backup_id)
        if backup is None:
            continue
        fixtures += 1
        try:
            objects_removed += fixture_service.delete_fixture_objects(
                backup.repository_prefix
            )
        except fixture_service.FixtureError as exc:
            logger.warning(
                "Refused to clean a fixture prefix",
                extra={"context": {"backup_id": backup_id, "reason": str(exc)}},
            )
            continue
        for run in verification_service.list_runs(db, backup_id=backup_id, limit=200):
            for check in verification_service.get_checks(db, run.verification_id):
                db.delete(check)
            db.delete(run)
        db.flush()
        for snapshot in db.query(FeatureSnapshot).filter(
            FeatureSnapshot.backup_id == backup_id
        ):
            db.delete(snapshot)
        db.flush()
        scenario.backup_id = None
        scenario.verification_id = None
        db.delete(backup)
        records_removed += 1
    db.commit()

    return FixtureCleanupResponse(
        research_run_id=run_id,
        fixtures_removed=fixtures,
        objects_removed=objects_removed,
        backup_records_removed=records_removed,
        note=(
            "Only backups carrying the research fixture identifier prefix were "
            "touched. Real backup packages and real backup records were not."
        ),
    )
