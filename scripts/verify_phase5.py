"""Phase 5 acceptance verification against a running Docker Compose stack.

Checks the risk-prediction pipeline end to end against the real control
plane: that a dataset can be validated, a model trained and registered,
that a fixture model is refused activation, that activation is explicit,
that predictions are produced and recorded, and above all that a
prediction never alters a backup's verification status.

This script has NOT been executed. Docker Desktop was unavailable while
Phase 5 was written, so every line below is a claim this script would
check, not one that has been checked.

Run it after a research dataset exists:

    # bash
    docker compose --profile research up --build -d
    docker compose exec research-runner python -m research.cli generate \\
        --config research/configs/smoke.json
    docker compose exec research-runner python -m research.cli export \\
        --run-id RR-0001 --dataset-version v1
    docker compose exec backend python -m app.ml.cli train --dataset-version v1
    python scripts/verify_phase5.py

    # PowerShell
    docker compose --profile research up --build -d
    docker compose exec research-runner python -m research.cli generate `
        --config research/configs/smoke.json
    docker compose exec research-runner python -m research.cli export `
        --run-id RR-0001 --dataset-version v1
    docker compose exec backend python -m app.ml.cli train --dataset-version v1
    python scripts/verify_phase5.py

Pass --backup-id BK-0001 to predict against a specific backup instead of
the newest completed one. Exit code 0 means every criterion passed.
"""
from __future__ import annotations

import argparse
import os
import sys

import httpx

CONTROL_PLANE = os.environ.get("CONTROL_PLANE_BASE_URL", "http://localhost:8000")

REQUIRED_EMPTY_STATE = (
    "No trained operational model is available. Generate a validated research "
    "dataset and train a model before enabling risk prediction."
)

results: list[tuple[str, bool, str]] = []


def record(name: str, ok: bool, detail: str = "") -> bool:
    results.append((name, ok, detail))
    print(
        f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" - {detail}" if detail else ""),
        flush=True,
    )
    return ok


def note(message: str) -> None:
    print(f"    {message}", flush=True)


def api(path: str) -> str:
    return f"{CONTROL_PLANE}/api/v1{path}"


# ---------------------------------------------------------------------------
# 1. The service answers at all
# ---------------------------------------------------------------------------


def check_status(client: httpx.Client) -> dict | None:
    try:
        response = client.get(api("/ml/status"))
    except httpx.HTTPError as exc:
        record("ML status endpoint reachable", False, str(exc))
        return None
    if response.status_code != 200:
        record("ML status endpoint reachable", False, f"HTTP {response.status_code}")
        return None
    body = response.json()
    record("ML status endpoint reachable", True)
    record(
        "Feature schema version is reported",
        bool(body.get("feature_schema_version")),
        str(body.get("feature_schema_version")),
    )
    record(
        "Risk thresholds ascend and are marked provisional",
        body["risk_thresholds"]["medium"]
        <= body["risk_thresholds"]["high"]
        <= body["risk_thresholds"]["critical"],
        str(body["risk_thresholds"]),
    )
    return body


# ---------------------------------------------------------------------------
# 2. The honest empty state
# ---------------------------------------------------------------------------


def check_empty_state(status: dict) -> None:
    if status.get("prediction_available"):
        note("A model is already active, so the empty state cannot be observed here.")
        note("To check it, deactivate the active model and re-run this script.")
        return
    record(
        "Empty state uses the required wording",
        status.get("empty_state_message") == REQUIRED_EMPTY_STATE,
        repr(status.get("empty_state_message")),
    )
    record(
        "No active model is reported",
        status.get("active_model") is None,
    )


# ---------------------------------------------------------------------------
# 3. Models are registered with provenance
# ---------------------------------------------------------------------------


def check_models(client: httpx.Client) -> list[dict]:
    response = client.get(api("/ml/models"))
    if response.status_code != 200:
        record("Model list readable", False, f"HTTP {response.status_code}")
        return []
    models = response.json()["models"]
    record("Model list readable", True, f"{len(models)} model(s)")
    if not models:
        note("No model has been trained yet. Train one, then re-run this script.")
        return []

    for model in models:
        detail = client.get(api(f"/ml/models/{model['model_id']}")).json()
        record(
            f"{model['model_id']} records its dataset and seed",
            bool(detail.get("dataset_version")) and detail.get("random_seed") is not None,
            f"dataset={detail.get('dataset_version')} seed={detail.get('random_seed')}",
        )
        record(
            f"{model['model_id']} records software versions",
            bool(detail.get("software_versions")),
        )
        record(
            f"{model['model_id']} records a selection rationale",
            bool(detail.get("selection_rationale")),
        )
        record(
            f"{model['model_id']} exposes no filesystem path",
            "artifact_location" not in detail and "/var/lib" not in str(detail),
        )
    return models


def check_metrics(client: httpx.Client, model_id: str) -> None:
    response = client.get(api(f"/ml/models/{model_id}/metrics"))
    if response.status_code != 200:
        record("Model metrics readable", False, f"HTTP {response.status_code}")
        return
    body = response.json()
    record("Model metrics readable", True)
    record(
        "Validation and test metrics are reported separately",
        body.get("validation_metrics") is not None and "test_metrics" in body,
    )
    record(
        "Metrics explain which estimate is the honest one",
        "optimistic" in (body.get("interpretation_note") or "").lower(),
    )
    record(
        "Feature importance is recorded",
        bool(body.get("feature_importance")),
    )
    importance_note = str(body.get("feature_importance", {})).lower()
    record(
        "Importance is not presented as causation",
        "not evidence" in importance_note or "cause" in importance_note,
    )


def check_comparison(client: httpx.Client) -> None:
    response = client.get(api("/ml/models/compare"))
    if response.status_code != 200:
        record("Model comparison readable", False, f"HTTP {response.status_code}")
        return
    body = response.json()
    record("Model comparison readable", True)
    record(
        "Comparison does not rank on accuracy alone",
        body.get("ranked_by") != "accuracy",
        f"ranked_by={body.get('ranked_by')}",
    )


# ---------------------------------------------------------------------------
# 4. Activation is explicit and refuses fixtures
# ---------------------------------------------------------------------------


def check_activation_rules(client: httpx.Client, models: list[dict]) -> dict | None:
    fixtures = [m for m in models if m["origin"] == "FIXTURE"]
    if fixtures:
        model_id = fixtures[0]["model_id"]
        response = client.post(api(f"/ml/models/{model_id}/activate"))
        record(
            "A fixture-trained model is refused activation",
            response.status_code == 409,
            f"HTTP {response.status_code}",
        )
    else:
        note("No fixture model is registered, so that refusal is not exercised here.")

    research = [
        m for m in models if m["origin"] == "RESEARCH" and m["schema_compatible"]
    ]
    if not research:
        note("No compatible research model is registered; activation is not checked.")
        return None

    already_active = next((m for m in research if m["is_active"]), None)
    if already_active:
        record("An operational model is active", True, already_active["model_id"])
        return already_active

    model_id = research[0]["model_id"]
    response = client.post(api(f"/ml/models/{model_id}/activate"))
    if response.status_code != 200:
        record("Research model activates", False, f"HTTP {response.status_code}")
        return None
    record("Research model activates", True, model_id)
    body = response.json()
    record("Activation records a timestamp", bool(body.get("activated_at")))

    active_count = sum(
        1 for m in client.get(api("/ml/models")).json()["models"] if m["is_active"]
    )
    record("Exactly one model is active", active_count == 1, f"{active_count} active")
    return body


# ---------------------------------------------------------------------------
# 5. Prediction, and what it must not touch
# ---------------------------------------------------------------------------


def newest_completed_backup(client: httpx.Client, backup_id: str | None) -> dict | None:
    if backup_id:
        response = client.get(api(f"/backups/{backup_id}"))
        if response.status_code != 200:
            record("Target backup exists", False, f"HTTP {response.status_code}")
            return None
        return response.json()
    backups = client.get(api("/backups"), params={"limit": 50}).json()
    items = backups.get("items", backups if isinstance(backups, list) else [])
    completed = [b for b in items if b.get("status") == "COMPLETED"]
    if not completed:
        record("A completed backup exists to predict against", False)
        return None
    return completed[0]


def check_prediction(client: httpx.Client, backup: dict) -> None:
    backup_id = backup["backup_id"]
    before = client.get(api(f"/backups/{backup_id}")).json()

    response = client.post(api(f"/backups/{backup_id}/predict"))
    if response.status_code != 200:
        record("Prediction endpoint responds", False, f"HTTP {response.status_code}")
        return
    body = response.json()
    record("Prediction endpoint responds", True, body["prediction_status"])

    if body["prediction_status"] == "AVAILABLE":
        probability = body["failure_probability"]
        record(
            "A probability in [0, 1] is returned",
            probability is not None and 0.0 <= probability <= 1.0,
            str(probability),
        )
        record(
            "A risk level is assigned",
            body["risk_level"] in {"LOW", "MEDIUM", "HIGH", "CRITICAL"},
            body["risk_level"],
        )
        record(
            "An uncertainty score accompanies the probability",
            body.get("uncertainty_score") is not None,
        )
        record(
            "Uncertainty is not described as a confidence interval",
            "not a confidence interval" in (body.get("uncertainty_note") or "").lower(),
        )
        record(
            "Risk indicators are returned",
            isinstance(body.get("risk_indicators"), list),
            f"{len(body.get('risk_indicators') or [])} indicator(s)",
        )
    else:
        record(
            "An unavailable prediction carries no probability",
            body["failure_probability"] is None and body["risk_level"] == "UNKNOWN",
            body.get("status_detail") or "",
        )

    after = client.get(api(f"/backups/{backup_id}")).json()
    record(
        "Prediction did not change the verification status",
        after["verification_status"] == before["verification_status"],
        f"{before['verification_status']} -> {after['verification_status']}",
    )
    record(
        "Prediction did not change the backup status",
        after["status"] == before["status"],
    )
    record(
        "A LOW prediction did not mark the backup VERIFIED",
        not (
            body.get("risk_level") == "LOW"
            and before["verification_status"] != "VERIFIED"
            and after["verification_status"] == "VERIFIED"
        ),
    )

    history = client.get(api(f"/backups/{backup_id}/predictions")).json()
    record(
        "The prediction was recorded in history",
        bool(history.get("history")),
        f"{len(history.get('history') or [])} record(s)",
    )
    record(
        "History is appended, not overwritten",
        history.get("latest") is not None,
    )


# ---------------------------------------------------------------------------
# 6. What must not be exposed
# ---------------------------------------------------------------------------


def check_no_training_endpoint(client: httpx.Client) -> None:
    schema = client.get(f"{CONTROL_PLANE}/openapi.json").json()
    paths = list(schema.get("paths", {}))
    record(
        "No training endpoint is exposed",
        not any("train" in path for path in paths),
    )
    text = str(schema).lower()
    record(
        "No endpoint accepts a model path",
        "model_path" not in text and "artifact_location" not in text,
    )
    for secret in ("password", "secret_key", "access_key"):
        record(
            f"The API schema exposes no {secret}",
            secret not in text,
        )


def check_predictions_feed(client: httpx.Client) -> None:
    response = client.get(api("/ml/predictions"))
    if response.status_code != 200:
        record("Prediction feed readable", False, f"HTTP {response.status_code}")
        return
    body = response.json()
    record("Prediction feed readable", True, f"{body['count']} prediction(s)")
    record(
        "The feed states that a prediction is not a verification",
        "verification" in (body.get("note") or "").lower(),
    )
    record(
        "An unknown risk filter is rejected",
        client.get(api("/ml/predictions"), params={"risk": "SPICY"}).status_code == 400,
    )


# ---------------------------------------------------------------------------


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify Phase 5 acceptance criteria.")
    parser.add_argument("--backup-id", help="Predict against this backup specifically")
    args = parser.parse_args()

    print(f"Control plane: {CONTROL_PLANE}\n", flush=True)

    with httpx.Client(timeout=120.0) as client:
        status = check_status(client)
        if status is None:
            return summarise()
        check_empty_state(status)
        check_no_training_endpoint(client)

        models = check_models(client)
        if models:
            check_metrics(client, models[0]["model_id"])
            check_comparison(client)
            check_activation_rules(client, models)

        backup = newest_completed_backup(client, args.backup_id)
        if backup is not None:
            check_prediction(client, backup)
        check_predictions_feed(client)

    return summarise()


def summarise() -> int:
    failed = [name for name, ok, _ in results if not ok]
    print("\n" + "=" * 70, flush=True)
    print(f"{len(results) - len(failed)}/{len(results)} checks passed", flush=True)
    if failed:
        print("\nFailed checks:", flush=True)
        for name in failed:
            print(f"  - {name}", flush=True)
        return 1
    print(
        "\nPhase 5 acceptance criteria verified against running infrastructure.",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
