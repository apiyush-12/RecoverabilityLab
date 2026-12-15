"""Prediction against a live backup record.

The behaviour these tests protect is mostly about restraint. With no
model there is no number. With a model, the prediction is written to its
own table and the backup's verification status is left exactly as it
was, because an estimate is not a verification.
"""
from __future__ import annotations

import pytest

from app.ml import inference, registry
from app.ml.config import TrainingConfig, models_root
from app.ml.inference import (
    DISABLED_MESSAGE,
    MANY_MISSING_RATIO,
    NO_MODEL_MESSAGE,
    InferenceError,
    input_quality_flags,
    latest_prediction,
    predict_backup,
    predict_backups,
    prediction_history,
)
from app.ml.preprocessing import build_frame, describe_training_data, feature_layout
from app.ml.registry import MODEL_FILE, save_model
from app.ml.training import train
from app.models import Backup, MLPrediction
from app.models.enums import (
    INPUT_MANY_MISSING,
    INPUT_NO_HISTORY,
    INPUT_OUT_OF_RANGE,
    INPUT_UNSEEN_CATEGORY,
    MODEL_ORIGIN_RESEARCH,
    PREDICTION_AVAILABLE,
    PREDICTION_ERROR,
    PREDICTION_INCOMPATIBLE_SCHEMA,
    PREDICTION_INSUFFICIENT_DATA,
    PREDICTION_MODEL_UNAVAILABLE,
    RISK_LEVELS,
    RISK_UNKNOWN,
)
from app.research.schema import predictor_names
from tests.ml_helpers import build_fixture_dataset, load_fixture


@pytest.fixture(scope="module")
def trained(request):
    directory = build_fixture_dataset(
        request.config.invocation_params.dir / ".ml-inference-fixture"
    )
    return train(
        load_fixture(directory), TrainingConfig(dataset_version="fixture-v1", seed=31)
    )


@pytest.fixture()
def active_model(db_session, trained):
    """A model made operational. Relabelled to RESEARCH only a test can do."""
    record = save_model(db_session, trained, model_version="v001")
    record.origin = MODEL_ORIGIN_RESEARCH
    db_session.commit()
    return registry.activate(db_session, record)


# ---------------------------------------------------------------------------
# No model
# ---------------------------------------------------------------------------


def test_no_model_gives_no_probability(db_session, completed_backup):
    result = predict_backup(db_session, completed_backup)
    assert result.status == PREDICTION_MODEL_UNAVAILABLE
    assert result.failure_probability is None


def test_no_model_gives_the_unknown_risk_level(db_session, completed_backup):
    """Not LOW. An absent estimate must never read as a safe one."""
    assert predict_backup(db_session, completed_backup).risk_level == RISK_UNKNOWN


def test_no_model_uses_the_required_wording(db_session, completed_backup):
    result = predict_backup(db_session, completed_backup)
    assert result.status_detail == NO_MODEL_MESSAGE


def test_the_required_wording_is_exact():
    assert NO_MODEL_MESSAGE == (
        "No trained operational model is available. Generate a validated research "
        "dataset and train a model before enabling risk prediction."
    )


def test_disabled_ml_reports_as_unavailable(db_session, completed_backup, monkeypatch):
    from app.config import get_settings

    settings = get_settings()
    monkeypatch.setattr(settings, "ml_enabled", False)
    result = predict_backup(db_session, completed_backup)
    assert result.status == PREDICTION_MODEL_UNAVAILABLE
    assert result.status_detail == DISABLED_MESSAGE
    assert result.failure_probability is None


def test_a_model_that_is_only_registered_is_not_used(db_session, completed_backup, trained):
    """READY is not ACTIVE."""
    save_model(db_session, trained, model_version="v001")
    assert predict_backup(db_session, completed_backup).status == (
        PREDICTION_MODEL_UNAVAILABLE
    )


# ---------------------------------------------------------------------------
# With a model
# ---------------------------------------------------------------------------


def test_prediction_produces_a_probability(db_session, completed_backup, active_model):
    result = predict_backup(db_session, completed_backup)
    assert result.status == PREDICTION_AVAILABLE
    assert 0.0 <= result.failure_probability <= 1.0


def test_prediction_bands_the_risk(db_session, completed_backup, active_model):
    assert predict_backup(db_session, completed_backup).risk_level in RISK_LEVELS


def test_prediction_records_the_model_it_used(db_session, completed_backup, active_model):
    result = predict_backup(db_session, completed_backup)
    assert result.model_id == active_model.model_id
    assert result.model_version == active_model.model_version


def test_prediction_reports_uncertainty(db_session, completed_backup, active_model):
    result = predict_backup(db_session, completed_backup)
    assert result.uncertainty_score is not None
    assert 0.0 <= result.uncertainty_score <= 1.0


def test_uncertainty_is_not_called_a_confidence_interval(
    db_session, completed_backup, active_model
):
    note = predict_backup(db_session, completed_backup).uncertainty_note.lower()
    assert "not a confidence interval" in note
    assert "not evidence" in note


def test_prediction_reports_risk_indicators(db_session, completed_backup, active_model):
    result = predict_backup(db_session, completed_backup)
    assert isinstance(result.risk_indicators, list)
    for indicator in result.risk_indicators:
        assert {"feature", "value", "description", "kind"} == set(indicator)


def test_prediction_records_its_duration(db_session, completed_backup, active_model):
    assert predict_backup(db_session, completed_backup).inference_duration_ms is not None


def test_prediction_is_persisted(db_session, completed_backup, active_model):
    result = predict_backup(db_session, completed_backup)
    stored = db_session.get(MLPrediction, result.prediction_id)
    assert stored is not None
    assert stored.backup_id == completed_backup.backup_id


def test_prediction_can_be_run_without_persisting(db_session, completed_backup, active_model):
    result = predict_backup(db_session, completed_backup, persist=False)
    assert result.prediction_id is None
    assert db_session.query(MLPrediction).count() == 0


# ---------------------------------------------------------------------------
# A prediction is not a verification
# ---------------------------------------------------------------------------


def test_prediction_does_not_change_the_verification_status(
    db_session, completed_backup, active_model
):
    before = db_session.get(Backup, completed_backup.backup_id).verification_status
    predict_backup(db_session, completed_backup)
    after = db_session.get(Backup, completed_backup.backup_id).verification_status
    assert after == before == "UNTESTED"


def test_prediction_does_not_change_the_backup_status(
    db_session, completed_backup, active_model
):
    before = db_session.get(Backup, completed_backup.backup_id).status
    predict_backup(db_session, completed_backup)
    assert db_session.get(Backup, completed_backup.backup_id).status == before


def test_a_low_risk_backup_is_not_marked_verified(
    db_session, completed_backup, active_model
):
    predict_backup(db_session, completed_backup)
    backup = db_session.get(Backup, completed_backup.backup_id)
    assert backup.verification_status != "VERIFIED"


def test_predictions_are_appended_not_overwritten(
    db_session, completed_backup, active_model
):
    predict_backup(db_session, completed_backup)
    predict_backup(db_session, completed_backup)
    assert len(prediction_history(db_session, completed_backup.backup_id)) == 2


def test_latest_prediction_is_the_most_recent(db_session, completed_backup, active_model):
    first = predict_backup(db_session, completed_backup)
    second = predict_backup(db_session, completed_backup)
    latest = latest_prediction(db_session, completed_backup.backup_id)
    assert latest.prediction_id == second.prediction_id != first.prediction_id


# ---------------------------------------------------------------------------
# Refusals
# ---------------------------------------------------------------------------


def test_an_incomplete_backup_is_not_scored(db_session, failed_backup, active_model):
    result = predict_backup(db_session, failed_backup)
    assert result.status == PREDICTION_INSUFFICIENT_DATA
    assert result.failure_probability is None


def test_a_schema_mismatch_is_reported(db_session, completed_backup, active_model):
    active_model.feature_schema_version = "0.1"
    db_session.commit()
    result = predict_backup(db_session, completed_backup)
    assert result.status == PREDICTION_INCOMPATIBLE_SCHEMA
    assert result.failure_probability is None


def test_a_tampered_artifact_blocks_prediction(db_session, completed_backup, active_model):
    registry.clear_cache()
    path = models_root() / active_model.artifact_location / MODEL_FILE
    path.write_bytes(b"tampered")
    result = predict_backup(db_session, completed_backup)
    assert result.status == PREDICTION_MODEL_UNAVAILABLE
    assert result.failure_probability is None


def test_a_broken_estimator_is_reported_as_an_error(
    db_session, completed_backup, active_model, monkeypatch
):
    bundle = registry.load_bundle(active_model)

    class Broken:
        def predict_proba(self, frame):
            raise ValueError("exploded")

    monkeypatch.setattr(bundle, "estimator", Broken())
    result = predict_backup(db_session, completed_backup)
    assert result.status == PREDICTION_ERROR
    assert result.failure_probability is None


# ---------------------------------------------------------------------------
# Batches
# ---------------------------------------------------------------------------


def test_a_batch_is_scored(db_session, completed_backup, active_model):
    results = predict_backups(db_session, [completed_backup, completed_backup])
    assert len(results) == 2


def test_an_oversized_batch_is_refused(db_session, completed_backup, active_model):
    with pytest.raises(InferenceError, match="maximum"):
        predict_backups(db_session, [completed_backup] * 10_000)


# ---------------------------------------------------------------------------
# Input quality
# ---------------------------------------------------------------------------


def _distribution():
    columns = ["file_count", "backup_method"]
    rows = [
        {"file_count": 10, "backup_method": "PG_DUMP"},
        {"file_count": 20, "backup_method": "PG_DUMP"},
        {"file_count": 30, "backup_method": "PG_DUMP_CUSTOM"},
    ]
    return describe_training_data(build_frame(rows, columns), feature_layout(columns))


def test_mostly_missing_input_is_flagged():
    features = {name: None for name in predictor_names()}
    assert INPUT_MANY_MISSING in input_quality_flags(features, predictor_names(), None)


def test_a_complete_record_is_not_flagged_as_missing():
    features = {name: 1 for name in predictor_names()}
    assert INPUT_MANY_MISSING not in input_quality_flags(features, predictor_names(), None)


def test_no_history_is_flagged():
    features = {
        "previous_backup_count": 0,
        "previous_verification_count": 0,
        "previous_verification_failure_rate": None,
    }
    assert INPUT_NO_HISTORY in input_quality_flags(features, list(features), None)


def test_history_present_is_not_flagged():
    features = {
        "previous_backup_count": 4,
        "previous_verification_count": 2,
        "previous_verification_failure_rate": 0.1,
    }
    assert INPUT_NO_HISTORY not in input_quality_flags(features, list(features), None)


def test_a_value_above_the_training_range_is_flagged():
    flags = input_quality_flags({"file_count": 10_000}, ["file_count"], _distribution())
    assert INPUT_OUT_OF_RANGE in flags


def test_a_value_below_the_training_range_is_flagged():
    flags = input_quality_flags({"file_count": -5}, ["file_count"], _distribution())
    assert INPUT_OUT_OF_RANGE in flags


def test_a_value_inside_the_training_range_is_not_flagged():
    flags = input_quality_flags({"file_count": 15}, ["file_count"], _distribution())
    assert INPUT_OUT_OF_RANGE not in flags


def test_an_unseen_category_is_flagged():
    flags = input_quality_flags(
        {"backup_method": "SOMETHING_NEW"}, ["backup_method"], _distribution()
    )
    assert INPUT_UNSEEN_CATEGORY in flags


def test_a_known_category_is_not_flagged():
    flags = input_quality_flags(
        {"backup_method": "PG_DUMP"}, ["backup_method"], _distribution()
    )
    assert INPUT_UNSEEN_CATEGORY not in flags


def test_the_missing_ratio_threshold_is_explicit():
    assert 0 < MANY_MISSING_RATIO < 1


def test_flags_travel_with_a_real_prediction(db_session, completed_backup, active_model):
    result = predict_backup(db_session, completed_backup)
    assert isinstance(result.input_quality_flags, list)


def test_recent_predictions_can_be_filtered_by_risk(
    db_session, completed_backup, active_model
):
    result = predict_backup(db_session, completed_backup)
    matching = inference.recent_predictions(db_session, risk=result.risk_level)
    assert matching
    assert all(record.risk_level == result.risk_level for record in matching)
