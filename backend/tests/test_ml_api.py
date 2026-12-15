"""Risk-prediction HTTP endpoints.

Also a check on what is *not* exposed: there is no training endpoint, and
no request shape that can name a file for the server to load.
"""
from __future__ import annotations

import pytest

from app.ml import registry
from app.ml.config import TrainingConfig
from app.ml.inference import NO_MODEL_MESSAGE
from app.ml.registry import save_model
from app.ml.training import train
from app.models.enums import MODEL_ORIGIN_RESEARCH
from tests.ml_helpers import build_fixture_dataset, load_fixture


@pytest.fixture(scope="module")
def trained(request):
    directory = build_fixture_dataset(
        request.config.invocation_params.dir / ".ml-api-fixture"
    )
    return train(
        load_fixture(directory), TrainingConfig(dataset_version="fixture-v1", seed=17)
    )


@pytest.fixture()
def fixture_model(db_session, trained):
    return save_model(db_session, trained, model_version="v001")


@pytest.fixture()
def research_model(db_session, fixture_model):
    fixture_model.origin = MODEL_ORIGIN_RESEARCH
    db_session.commit()
    return fixture_model


@pytest.fixture()
def active_model(db_session, research_model):
    return registry.activate(db_session, research_model)


# ---------------------------------------------------------------------------
# Status
# ---------------------------------------------------------------------------


def test_status_is_available_without_any_model(client):
    response = client.get("/api/v1/ml/status")
    assert response.status_code == 200
    body = response.json()
    assert body["prediction_available"] is False
    assert body["active_model"] is None


def test_status_carries_the_required_empty_state_wording(client):
    body = client.get("/api/v1/ml/status").json()
    assert body["empty_state_message"] == NO_MODEL_MESSAGE


def test_status_reports_the_feature_schema(client):
    assert client.get("/api/v1/ml/status").json()["feature_schema_version"]


def test_status_marks_the_thresholds_provisional(client):
    thresholds = client.get("/api/v1/ml/status").json()["risk_thresholds"]
    assert thresholds["provisional"] is True
    assert thresholds["medium"] < thresholds["high"] < thresholds["critical"]


def test_status_becomes_available_with_an_active_model(client, active_model):
    body = client.get("/api/v1/ml/status").json()
    assert body["prediction_available"] is True
    assert body["active_model"]["model_id"] == active_model.model_id
    assert body["empty_state_message"] is None


def test_status_counts_registered_models(client, fixture_model):
    body = client.get("/api/v1/ml/status").json()
    assert body["registered_model_count"] == 1
    assert body["research_model_count"] == 0


# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------


def test_models_list_is_empty_to_begin_with(client):
    body = client.get("/api/v1/ml/models").json()
    assert body["count"] == 0
    assert body["models"] == []


def test_models_list_returns_the_registered_model(client, fixture_model):
    body = client.get("/api/v1/ml/models").json()
    assert body["count"] == 1
    assert body["models"][0]["model_id"] == fixture_model.model_id


def test_a_fixture_model_is_listed_as_not_activatable(client, fixture_model):
    model = client.get("/api/v1/ml/models").json()["models"][0]
    assert model["origin"] == "FIXTURE"
    assert model["activatable"] is False


def test_a_research_model_is_listed_as_activatable(client, research_model):
    model = client.get("/api/v1/ml/models").json()["models"][0]
    assert model["activatable"] is True


def test_model_detail_includes_provenance(client, fixture_model):
    body = client.get(f"/api/v1/ml/models/{fixture_model.model_id}").json()
    assert body["dataset_version"] == "fixture-v1"
    assert body["random_seed"] == 17
    assert body["software_versions"]["scikit_learn"]


def test_model_detail_does_not_leak_a_filesystem_path(client, fixture_model):
    body = client.get(f"/api/v1/ml/models/{fixture_model.model_id}").json()
    assert "artifact_location" not in body
    assert "/var/lib" not in str(body)


def test_unknown_model_is_a_404(client):
    assert client.get("/api/v1/ml/models/ML-9999").status_code == 404


def test_model_metrics_separate_validation_from_test(client, fixture_model):
    body = client.get(f"/api/v1/ml/models/{fixture_model.model_id}/metrics").json()
    assert body["validation_metrics"]["partition"] == "validation"
    assert body["test_metrics"]["partition"] == "test"


def test_model_metrics_explain_which_estimate_is_honest(client, fixture_model):
    body = client.get(f"/api/v1/ml/models/{fixture_model.model_id}/metrics").json()
    assert "optimistic" in body["interpretation_note"].lower()


def test_model_metrics_include_calibration_and_uncertainty(client, fixture_model):
    body = client.get(f"/api/v1/ml/models/{fixture_model.model_id}/metrics").json()
    assert body["calibration"]
    assert body["uncertainty"]


def test_metrics_for_an_unknown_model_is_a_404(client):
    assert client.get("/api/v1/ml/models/ML-9999/metrics").status_code == 404


def test_comparison_ranks_by_average_precision(client, fixture_model):
    body = client.get("/api/v1/ml/models/compare").json()
    assert body["ranked_by"] == "average_precision"
    assert "accuracy" in body["note"].lower()


def test_comparison_route_is_not_shadowed_by_the_model_id_route(client):
    """/models/compare must not be read as a model called "compare"."""
    assert client.get("/api/v1/ml/models/compare").status_code == 200


# ---------------------------------------------------------------------------
# Activation
# ---------------------------------------------------------------------------


def test_activating_a_fixture_model_is_refused(client, fixture_model):
    response = client.post(f"/api/v1/ml/models/{fixture_model.model_id}/activate")
    assert response.status_code == 409
    assert "cannot be activated" in response.json()["detail"]


def test_activating_a_research_model_succeeds(client, research_model):
    response = client.post(f"/api/v1/ml/models/{research_model.model_id}/activate")
    assert response.status_code == 200
    assert response.json()["is_active"] is True


def test_activating_an_unknown_model_is_a_404(client):
    assert client.post("/api/v1/ml/models/ML-9999/activate").status_code == 404


def test_deactivation_stands_the_model_down(client, active_model):
    response = client.post(f"/api/v1/ml/models/{active_model.model_id}/deactivate")
    assert response.status_code == 200
    assert response.json()["is_active"] is False
    assert client.get("/api/v1/ml/status").json()["prediction_available"] is False


def test_deactivating_an_inactive_model_is_a_409(client, fixture_model):
    assert (
        client.post(f"/api/v1/ml/models/{fixture_model.model_id}/deactivate").status_code
        == 409
    )


# ---------------------------------------------------------------------------
# Predictions
# ---------------------------------------------------------------------------


def test_predicting_without_a_model_returns_200_and_a_reason(client, completed_backup):
    """Unavailable is an answer, not an error."""
    response = client.post(f"/api/v1/backups/{completed_backup.backup_id}/predict")
    assert response.status_code == 200
    body = response.json()
    assert body["prediction_status"] == "MODEL_UNAVAILABLE"
    assert body["failure_probability"] is None
    assert body["risk_level"] == "UNKNOWN"


def test_predicting_with_a_model_returns_a_probability(
    client, completed_backup, active_model
):
    body = client.post(f"/api/v1/backups/{completed_backup.backup_id}/predict").json()
    assert body["prediction_status"] == "AVAILABLE"
    assert 0.0 <= body["failure_probability"] <= 1.0
    assert body["risk_level"] in {"LOW", "MEDIUM", "HIGH", "CRITICAL"}


def test_prediction_response_carries_the_uncertainty_caveat(
    client, completed_backup, active_model
):
    body = client.post(f"/api/v1/backups/{completed_backup.backup_id}/predict").json()
    assert "not a confidence interval" in body["uncertainty_note"].lower()


def test_predicting_an_unknown_backup_is_a_404(client):
    assert client.post("/api/v1/backups/BK-NOPE/predict").status_code == 404


def test_prediction_does_not_change_the_backup(client, completed_backup, active_model):
    before = client.get(f"/api/v1/backups/{completed_backup.backup_id}").json()
    client.post(f"/api/v1/backups/{completed_backup.backup_id}/predict")
    after = client.get(f"/api/v1/backups/{completed_backup.backup_id}").json()
    assert after["verification_status"] == before["verification_status"]
    assert after["status"] == before["status"]


def test_backup_predictions_are_empty_at_first(client, completed_backup):
    body = client.get(f"/api/v1/backups/{completed_backup.backup_id}/predictions").json()
    assert body["latest"] is None
    assert body["history"] == []
    assert body["empty_state_message"] == NO_MODEL_MESSAGE


def test_backup_predictions_list_the_history(client, completed_backup, active_model):
    client.post(f"/api/v1/backups/{completed_backup.backup_id}/predict")
    client.post(f"/api/v1/backups/{completed_backup.backup_id}/predict")
    body = client.get(f"/api/v1/backups/{completed_backup.backup_id}/predictions").json()
    assert len(body["history"]) == 2
    assert body["latest"]["prediction_id"] == body["history"][0]["prediction_id"]


def test_predictions_for_an_unknown_backup_is_a_404(client):
    assert client.get("/api/v1/backups/BK-NOPE/predictions").status_code == 404


def test_the_prediction_feed_is_empty_at_first(client):
    body = client.get("/api/v1/ml/predictions").json()
    assert body["count"] == 0
    assert set(body["risk_distribution"]) == {
        "LOW",
        "MEDIUM",
        "HIGH",
        "CRITICAL",
        "UNKNOWN",
    }


def test_the_prediction_feed_lists_predictions(client, completed_backup, active_model):
    client.post(f"/api/v1/backups/{completed_backup.backup_id}/predict")
    body = client.get("/api/v1/ml/predictions").json()
    assert body["count"] == 1
    assert "estimate" in body["note"].lower()


def test_the_feed_can_be_filtered_by_application(client, completed_backup, active_model):
    client.post(f"/api/v1/backups/{completed_backup.backup_id}/predict")
    body = client.get(
        "/api/v1/ml/predictions",
        params={"application_id": completed_backup.application_id},
    ).json()
    assert body["count"] == 1
    empty = client.get(
        "/api/v1/ml/predictions", params={"application_id": "nobody"}
    ).json()
    assert empty["count"] == 0


def test_an_unknown_risk_filter_is_a_400(client):
    assert client.get("/api/v1/ml/predictions", params={"risk": "SPICY"}).status_code == 400


# ---------------------------------------------------------------------------
# What is not exposed
# ---------------------------------------------------------------------------


def test_there_is_no_training_endpoint(client):
    """Training reads a dataset and writes executable artifacts. CLI only."""
    paths = {route.path for route in client.app.routes}
    assert not any("train" in path for path in paths)


def test_no_endpoint_accepts_a_model_path(client):
    schema = client.get("/openapi.json").json()
    text = str(schema).lower()
    assert "artifact_location" not in text
    assert "model_path" not in text


def test_the_existing_backup_routes_still_work(client, completed_backup):
    """Phase 5 added routes; it must not have shadowed any."""
    assert client.get(f"/api/v1/backups/{completed_backup.backup_id}").status_code == 200
    assert client.get("/api/v1/backups").status_code == 200
