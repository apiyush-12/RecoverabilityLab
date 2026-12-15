"""Research API tests: the mode gate, token enforcement, validation, downloads.

Every test here runs against the in-process TestClient. None of them require
Docker, and none of them generate research data.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from app.config import get_settings
from app.models.enums import (
    RESEARCH_RUN_PENDING,
    RESEARCH_RUN_RUNNING,
    RESEARCH_SCENARIO_COMPLETED,
)
from app.research import export as export_service
from tests.research_helpers import make_application

TOKEN = "unit-test-research-token"
HEADERS = {"X-Internal-Token": TOKEN}

CONFIG = {
    "config_version": 1,
    "name": "unit",
    "seed": 42,
    "scenario_count": 8,
    "workload_group_count": 4,
    "workload_profiles": ["SMALL"],
    "scenario_distribution": {
        "HEALTHY": 4,
        "MISSING_REFERENCED_OBJECT": 2,
        "CORRUPTED_BACKUP_ARTIFACT": 2,
    },
    "max_concurrent_scenarios": 1,
    "cleanup_policy": "AFTER_EACH_SCENARIO",
    "limits": {
        "max_scenarios": 20,
        "max_storage_mb": 1024,
        "max_duration_minutes": 120,
        "scenario_timeout_seconds": 2400,
    },
}


@pytest.fixture()
def research_off(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "research_mode_enabled", False, raising=False)
    monkeypatch.setattr(settings, "research_internal_token", "", raising=False)
    return settings


@pytest.fixture()
def research_on(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "research_mode_enabled", True, raising=False)
    monkeypatch.setattr(settings, "research_internal_token", TOKEN, raising=False)
    return settings


@pytest.fixture()
def research_on_without_token(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "research_mode_enabled", True, raising=False)
    monkeypatch.setattr(settings, "research_internal_token", "", raising=False)
    return settings


@pytest.fixture()
def created_run(client, db_session, research_on):
    make_application(db_session)
    response = client.post(
        "/api/v1/research/runs", json={"configuration": CONFIG}, headers=HEADERS
    )
    assert response.status_code == 201, response.text
    return response.json()


# ---------------------------------------------------------------------------
# Status and schema: readable whatever the mode
# ---------------------------------------------------------------------------


def test_status_reports_disabled_mode_honestly(client, research_off):
    body = client.get("/api/v1/research/status").json()

    assert body["research_mode_enabled"] is False
    assert body["generation_available"] is False
    assert "RESEARCH_MODE_ENABLED" in body["reason"]


def test_status_reports_enabled_mode(client, research_on):
    body = client.get("/api/v1/research/status").json()

    assert body["research_mode_enabled"] is True
    assert body["generation_available"] is True
    assert body["max_scenarios_per_run"] > 0


def test_enabled_without_a_token_is_not_generation_available(
    client, research_on_without_token
):
    body = client.get("/api/v1/research/status").json()

    assert body["research_mode_enabled"] is True
    assert body["generation_available"] is False


def test_feature_schema_is_published_and_leakage_free(client):
    body = client.get("/api/v1/research/feature-schema").json()

    assert body["target_column"] == "label"
    assert body["group_column"] == "workload_group_id"
    assert "scenario_type" not in body["approved_predictor_columns"]
    assert "label" not in body["approved_predictor_columns"]
    assert body["outcome_columns"]


# ---------------------------------------------------------------------------
# The gate on mutations
# ---------------------------------------------------------------------------


MUTATIONS = [
    ("post", "/api/v1/research/runs", {"configuration": CONFIG}),
    ("post", "/api/v1/research/runs/RR-0001/start", None),
    ("post", "/api/v1/research/runs/RR-0001/resume", None),
    ("post", "/api/v1/research/runs/RR-0001/cancel", None),
    ("post", "/api/v1/research/runs/RR-0001/finish", {}),
    ("patch", "/api/v1/research/scenarios/RS-0001-0000", {"status": "COMPLETED"}),
    ("post", "/api/v1/research/scenarios/RS-0001-0000/verify", {}),
    ("post", "/api/v1/research/datasets", {"dataset_version": "v1"}),
    ("post", "/api/v1/research/runs/RR-0001/cleanup-fixtures", None),
]


@pytest.mark.parametrize(("method", "url", "payload"), MUTATIONS)
def test_every_mutation_is_refused_when_research_mode_is_off(
    client, research_off, method, url, payload
):
    response = getattr(client, method)(url, json=payload, headers=HEADERS)

    assert response.status_code == 409
    assert "research mode is disabled" in response.text.lower()


@pytest.mark.parametrize(("method", "url", "payload"), MUTATIONS)
def test_every_mutation_requires_the_internal_token(
    client, research_on, method, url, payload
):
    response = getattr(client, method)(url, json=payload)

    assert response.status_code == 401


def test_a_wrong_token_is_rejected(client, research_on):
    response = client.post(
        "/api/v1/research/runs",
        json={"configuration": CONFIG},
        headers={"X-Internal-Token": "not-the-token"},
    )

    assert response.status_code == 401


def test_mutations_are_refused_when_no_token_is_configured(
    client, research_on_without_token
):
    response = client.post(
        "/api/v1/research/runs", json={"configuration": CONFIG}, headers=HEADERS
    )

    assert response.status_code == 503


# ---------------------------------------------------------------------------
# Runs
# ---------------------------------------------------------------------------


def test_create_run_returns_the_materialised_plan(client, created_run):
    assert created_run["status"] == RESEARCH_RUN_PENDING
    assert created_run["total_scenarios"] == 8

    scenarios = client.get(
        f"/api/v1/research/runs/{created_run['research_run_id']}/scenarios"
    ).json()
    assert len(scenarios) == 8
    assert all(scenario["actual_outcome"] is None for scenario in scenarios)


def test_create_run_rejects_an_invalid_configuration(client, research_on, db_session):
    make_application(db_session)
    broken = dict(CONFIG, scenario_count=0)

    response = client.post(
        "/api/v1/research/runs", json={"configuration": broken}, headers=HEADERS
    )

    assert response.status_code == 422


def test_create_run_rejects_a_second_active_run(client, created_run):
    response = client.post(
        "/api/v1/research/runs", json={"configuration": CONFIG}, headers=HEADERS
    )

    assert response.status_code == 409


def test_start_and_cancel_a_run(client, created_run):
    run_id = created_run["research_run_id"]

    started = client.post(f"/api/v1/research/runs/{run_id}/start", headers=HEADERS)
    assert started.status_code == 200
    assert started.json()["status"] == RESEARCH_RUN_RUNNING

    cancelled = client.post(f"/api/v1/research/runs/{run_id}/cancel", headers=HEADERS)
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "CANCELLED"


def test_an_unknown_run_is_a_404(client, research_on):
    assert client.get("/api/v1/research/runs/RR-9999").status_code == 404
    assert (
        client.post("/api/v1/research/runs/RR-9999/start", headers=HEADERS).status_code
        == 404
    )


def test_patching_a_scenario_cannot_change_its_expected_outcome(client, created_run):
    run_id = created_run["research_run_id"]
    before = client.get(f"/api/v1/research/runs/{run_id}/scenarios").json()[0]

    response = client.patch(
        f"/api/v1/research/scenarios/{before['scenario_id']}",
        json={"expected_outcome": "FAILED", "scenario_type": "HEALTHY", "label": 1},
        headers=HEADERS,
    )

    assert response.status_code in (200, 422)
    after = client.get(f"/api/v1/research/runs/{run_id}/scenarios").json()[0]
    assert after["expected_outcome"] == before["expected_outcome"]
    assert after["scenario_type"] == before["scenario_type"]


def test_patching_a_scenario_status_is_accepted(client, created_run):
    run_id = created_run["research_run_id"]
    scenario_id = client.get(f"/api/v1/research/runs/{run_id}/scenarios").json()[0][
        "scenario_id"
    ]

    response = client.patch(
        f"/api/v1/research/scenarios/{scenario_id}",
        json={"status": RESEARCH_SCENARIO_COMPLETED},
        headers=HEADERS,
    )

    assert response.status_code == 200
    assert response.json()["status"] == RESEARCH_SCENARIO_COMPLETED


# ---------------------------------------------------------------------------
# Datasets
# ---------------------------------------------------------------------------


def test_dataset_list_is_empty_before_any_export(client, research_on):
    assert client.get("/api/v1/research/datasets").json() == []


def test_exporting_with_no_scenarios_is_a_clear_error(client, research_on, db_session):
    response = client.post(
        "/api/v1/research/datasets",
        json={"dataset_version": "v-none", "run_ids": ["RR-9999"]},
        headers=HEADERS,
    )

    assert response.status_code in (404, 409, 422)


def test_an_unknown_dataset_is_a_404(client, research_on):
    assert client.get("/api/v1/research/datasets/DS-9999").status_code == 404
    assert client.get("/api/v1/research/datasets/DS-9999/quality").status_code == 404
    assert client.get("/api/v1/research/datasets/DS-9999/download").status_code == 404


def test_download_rejects_a_filename_outside_the_allowlist(
    client, research_on, db_session, tmp_path, monkeypatch
):
    monkeypatch.setattr(export_service, "dataset_root", lambda: Path(tmp_path))
    from app.models import DatasetVersion

    db_session.add(
        DatasetVersion(
            dataset_id="DS-0001",
            dataset_name="recoverability_restore_failure",
            dataset_version="v-x",
            feature_schema_version="1.0",
            source_research_runs="[]",
            export_location="datasets/v-x",
        )
    )
    db_session.commit()

    for attempt in ("../../.env", "..%2F.env", "secrets.txt", "/etc/passwd"):
        response = client.get(
            "/api/v1/research/datasets/DS-0001/download", params={"filename": attempt}
        )
        assert response.status_code == 400, attempt


def test_download_allowlisted_but_missing_file_is_a_404(client, research_on, db_session):
    from app.models import DatasetVersion

    db_session.add(
        DatasetVersion(
            dataset_id="DS-0002",
            dataset_name="recoverability_restore_failure",
            dataset_version="v-y",
            feature_schema_version="1.0",
            source_research_runs="[]",
            export_location="datasets/v-y",
        )
    )
    db_session.commit()

    response = client.get(
        "/api/v1/research/datasets/DS-0002/download", params={"filename": "features.csv"}
    )

    assert response.status_code == 404


# ---------------------------------------------------------------------------
# Existing API compatibility
# ---------------------------------------------------------------------------


def test_the_research_router_did_not_disturb_the_existing_api(client, registration_payload):
    assert client.get("/api/v1/health").status_code == 200
    assert client.get("/api/v1/applications").status_code == 200
    assert client.get("/api/v1/backups").status_code == 200
    assert client.get("/api/v1/verifications").status_code == 200


def test_research_endpoints_live_under_their_own_prefix(client):
    from app.main import app

    research_paths = [
        route.path for route in app.routes if "/research" in getattr(route, "path", "")
    ]

    assert research_paths
    assert all(path.startswith("/api/v1/research") for path in research_paths)
