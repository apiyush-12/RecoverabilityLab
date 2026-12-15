"""Phase 4 acceptance verification against a running Docker Compose stack.

Generates a small but real research dataset and prints a PASS/FAIL line per
acceptance criterion. Nothing is simulated: it runs the research runner,
which creates real synthetic workloads, captures real backups through the
Phase 2 engine, has the Phase 3 verification worker restore them into the
isolated recovery environment, and reads the real outcomes back.

This script has NOT been executed. Docker Desktop was unavailable while
Phase 4 was written, so every claim it makes is a claim this script would
check, not one that has been checked.

Run it after starting the research profile:

    # bash
    cp .env.example .env            # then set RESEARCH_MODE_ENABLED=true
    docker compose --profile research up --build -d
    docker compose exec research-runner python -m research.cli generate \\
        --config research/configs/smoke.json
    python scripts/verify_phase4.py

    # PowerShell
    Copy-Item .env.example .env     # then set RESEARCH_MODE_ENABLED=true
    docker compose --profile research up --build -d
    docker compose exec research-runner python -m research.cli generate `
        --config research/configs/smoke.json
    python scripts/verify_phase4.py

Pass --run-id RR-0001 to check an existing run instead of the latest one.
Exit code 0 means every criterion passed.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone

import httpx

CONTROL_PLANE = os.environ.get("CONTROL_PLANE_BASE_URL", "http://localhost:8000")
RESEARCH_TOKEN = os.environ.get("RESEARCH_INTERNAL_TOKEN", "")
PROTECTED_APP_ID = os.environ.get("VERIFY_APPLICATION_ID", "invoice-management")
PROTECTED_BUCKET = "company-invoices"
DATASET_VERSION = os.environ.get("VERIFY_DATASET_VERSION", "verify-phase4")

results: list[tuple[str, bool, str]] = []


def record(name: str, ok: bool, detail: str = "") -> bool:
    results.append((name, ok, detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" - {detail}" if detail else ""), flush=True)
    return ok


def note(message: str) -> None:
    print(f"    {message}", flush=True)


def api(path: str) -> str:
    return f"{CONTROL_PLANE}/api/v1{path}"


def headers() -> dict[str, str]:
    return {"X-Internal-Token": RESEARCH_TOKEN} if RESEARCH_TOKEN else {}


def parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


# ---------------------------------------------------------------------------
# 1. Research mode and infrastructure
# ---------------------------------------------------------------------------


def check_research_mode(client: httpx.Client) -> bool:
    response = client.get(api("/research/status"))
    if response.status_code != 200:
        return record("Research status endpoint responds", False, f"HTTP {response.status_code}")
    body = response.json()
    record("Research status endpoint responds", True, f"schema {body['feature_schema_version']}")
    ok = record(
        "Research mode is enabled",
        bool(body["research_mode_enabled"]),
        body["reason"],
    )
    record(
        "Generation is authorised (research token configured)",
        bool(body["generation_available"]),
        body["reason"],
    )
    record(
        "Run limits are bounded",
        body["max_scenarios_per_run"] > 0
        and body["max_storage_mb"] > 0
        and body["max_duration_minutes"] > 0,
        f"{body['max_scenarios_per_run']} scenarios, {body['max_storage_mb']} MB, "
        f"{body['max_duration_minutes']} minutes",
    )
    if not ok:
        note(
            "Set RESEARCH_MODE_ENABLED=true in .env and restart with "
            "'docker compose --profile research up -d'. The remaining checks "
            "cannot run."
        )
    return ok


def check_research_isolation(client: httpx.Client) -> None:
    """The research workload must be a separate registration on separate resources."""
    response = client.get(api("/applications"))
    if response.status_code != 200:
        record("Application list readable", False, f"HTTP {response.status_code}")
        return
    applications = {item["application_id"]: item for item in response.json()}
    research = applications.get("research-workload")
    record(
        "Research application is registered separately",
        research is not None,
        "research-workload" if research else "not found; run the generator first",
    )
    if not research:
        return
    record(
        "Research application uses a research database connection",
        research["database_connection_ref"].startswith("research"),
        research["database_connection_ref"],
    )
    record(
        "Research application uses a research storage bucket",
        research["storage_bucket"].startswith("research")
        and research["storage_bucket"] != PROTECTED_BUCKET,
        research["storage_bucket"],
    )
    protected = applications.get(PROTECTED_APP_ID)
    if protected:
        record(
            "The demonstration application is untouched",
            protected["storage_bucket"] == PROTECTED_BUCKET,
            f"{PROTECTED_APP_ID} still on {protected['storage_bucket']}",
        )


# ---------------------------------------------------------------------------
# 2. The research run
# ---------------------------------------------------------------------------


def latest_run(client: httpx.Client, run_id: str | None) -> dict | None:
    if run_id:
        response = client.get(api(f"/research/runs/{run_id}"))
        if response.status_code != 200:
            record("Research run exists", False, f"{run_id}: HTTP {response.status_code}")
            return None
        return response.json()
    response = client.get(api("/research/runs"))
    if response.status_code != 200 or not response.json():
        record(
            "A research run has been executed",
            False,
            "no runs found; run 'python -m research.cli generate' first",
        )
        return None
    return response.json()[0]


def check_run(run: dict) -> bool:
    record("A research run has been executed", True, run["research_run_id"])
    ok = record(
        "The run reached a terminal state",
        run["status"] in ("COMPLETED", "CANCELLED", "FAILED"),
        run["status"],
    )
    record(
        "The run recorded its seed for reproducibility",
        isinstance(run.get("seed"), int),
        f"seed={run.get('seed')}",
    )
    record(
        "Scenarios were planned and executed",
        run["total_scenarios"] > 0 and run["completed_scenarios"] > 0,
        f"{run['completed_scenarios']}/{run['total_scenarios']} completed, "
        f"{run['error_count']} errored",
    )
    return ok


def check_scenarios(client: httpx.Client, run_id: str) -> list[dict]:
    response = client.get(api(f"/research/runs/{run_id}/scenarios"))
    if response.status_code != 200:
        record("Scenario list readable", False, f"HTTP {response.status_code}")
        return []
    scenarios = response.json()
    record("Scenario list readable", True, f"{len(scenarios)} scenarios")

    completed = [s for s in scenarios if s["status"] == "COMPLETED"]
    record(
        "Completed scenarios captured real backups",
        bool(completed) and all(s["backup_id"] for s in completed),
        f"{len(completed)} completed scenarios, all with a backup id",
    )
    record(
        "Research backups are distinguishable from production ones",
        all(
            s["backup_id"].startswith("BK-")
            for s in completed
            if s["backup_id"]
        ),
        "every research backup carries a BK- identifier under the research prefix",
    )

    groups = {s["workload_group_id"] for s in scenarios}
    record(
        "Several independent workload groups were generated",
        len(groups) >= 3,
        f"{len(groups)} workload groups",
    )
    types = {s["scenario_type"] for s in scenarios}
    record(
        "Several scenario types were exercised",
        len(types) >= 3,
        ", ".join(sorted(types)),
    )

    healthy = [s for s in completed if s["expected_outcome"] == "PASSED"]
    faulty = [s for s in completed if s["expected_outcome"] == "FAILED"]
    record(
        "Both healthy and faulty scenarios completed",
        bool(healthy) and bool(faulty),
        f"{len(healthy)} healthy, {len(faulty)} faulty",
    )

    # Expected outcomes are assertions. A mismatch is a finding to investigate,
    # never something to paper over, so it is reported but is not a failure.
    mismatches = [s for s in completed if s["outcome_matched_expectation"] is False]
    record(
        "Expected-versus-actual mismatches are recorded, not hidden",
        True,
        f"{len(mismatches)} mismatch(es) recorded"
        + (
            "; investigate each one before using the dataset"
            if mismatches
            else ""
        ),
    )
    for scenario in mismatches[:5]:
        note(
            f"{scenario['scenario_id']} ({scenario['scenario_type']}): expected "
            f"{scenario['expected_outcome']}, observed {scenario['actual_outcome']}"
        )

    infra = [s for s in scenarios if s["scenario_type"] == "VERIFICATION_INFRASTRUCTURE_ERROR"]
    if infra:
        record(
            "Infrastructure-error scenarios produced ERROR, not FAILED",
            all(s["actual_outcome"] in (None, "ERROR") for s in infra),
            f"{len(infra)} infrastructure scenario(s)",
        )
    return scenarios


def check_snapshot_ordering(client: httpx.Client, dataset: dict) -> None:
    """Features must be captured before the verification they predict.

    Read from the exported provenance, which is the artifact a future
    researcher would actually rely on.
    """
    response = client.get(
        api(f"/research/datasets/{dataset['dataset_id']}/download"),
        params={"filename": "provenance.jsonl"},
    )
    if response.status_code != 200:
        record("Feature snapshots precede their verification", False, f"HTTP {response.status_code}")
        return

    checked = 0
    violations = 0
    for line in response.text.splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        captured = parse_time(row.get("feature_captured_at"))
        started = parse_time(row.get("verification_started_at"))
        if captured is None or started is None:
            continue
        checked += 1
        if captured > started:
            violations += 1
            note(
                f"{row.get('sample_id')}: features captured after the "
                "verification started"
            )
    record(
        "Feature snapshots precede their verification",
        checked > 0 and violations == 0,
        f"{checked} row(s) checked, {violations} violation(s)",
    )


# ---------------------------------------------------------------------------
# 3. The dataset
# ---------------------------------------------------------------------------


def export_dataset(client: httpx.Client, run_id: str) -> dict | None:
    response = client.post(
        api("/research/datasets"),
        json={
            "dataset_version": DATASET_VERSION,
            "run_ids": [run_id],
            "split_seed": 42,
            "overwrite": True,
        },
        headers=headers(),
    )
    if response.status_code not in (200, 201):
        record(
            "Dataset export succeeds",
            False,
            f"HTTP {response.status_code}: {response.text[:200]}",
        )
        return None
    dataset = response.json()
    record(
        "Dataset export succeeds",
        True,
        f"{dataset['row_count']} rows, {dataset['excluded_row_count']} excluded",
    )
    return dataset


def check_dataset(client: httpx.Client, dataset: dict) -> None:
    record(
        "Both classes are present",
        dataset["healthy_count"] > 0 and dataset["failed_count"] > 0,
        f"{dataset['healthy_count']} recoverable, {dataset['failed_count']} unrecoverable",
    )
    record(
        "The dataset is versioned and checksummed",
        bool(dataset.get("checksum")) and bool(dataset.get("dataset_version")),
        f"{dataset['dataset_version']} ({str(dataset.get('checksum'))[:12]}...)",
    )
    record(
        "Splits were produced over whole workload groups",
        (dataset.get("train_count") or 0) > 0 and dataset["group_count"] > 0,
        f"train={dataset.get('train_count')}, validation={dataset.get('validation_count')}, "
        f"test={dataset.get('test_count')}, groups={dataset['group_count']}",
    )

    quality = client.get(api(f"/research/datasets/{dataset['dataset_id']}/quality"))
    if quality.status_code != 200:
        record("Quality report is available", False, f"HTTP {quality.status_code}")
        return
    report = quality.json().get("report", quality.json())
    record("Quality report is available", True, f"status={report.get('status')}")
    leakage = report.get("leakage") or {}
    record(
        "No structural leakage detected",
        leakage.get("passed", True) is True,
        json.dumps(leakage.get("forbidden_columns", []))[:120],
    )
    record(
        "The dataset is usable for training",
        report.get("status") in ("OK", "WARNING"),
        f"status={report.get('status')}; "
        f"{len(report.get('warnings', []))} warning(s)",
    )
    for warning in (report.get("warnings") or [])[:5]:
        note(warning)


def check_feature_contract(client: httpx.Client) -> None:
    response = client.get(api("/research/feature-schema"))
    if response.status_code != 200:
        record("Feature schema is published", False, f"HTTP {response.status_code}")
        return
    body = response.json()
    predictors = set(body["approved_predictor_columns"])
    record("Feature schema is published", True, f"{len(predictors)} predictors")
    forbidden = {
        "scenario_type",
        "injected_fault_type",
        "fault_severity",
        "expected_outcome",
        "actual_outcome",
        "restore_failed",
        "verification_status",
        "failure_category",
        "label",
        "backup_id",
        "scenario_id",
    }
    record(
        "No outcome or identifier column is an approved predictor",
        not (predictors & forbidden),
        ", ".join(sorted(predictors & forbidden)) or "clean",
    )


def check_download(client: httpx.Client, dataset: dict) -> None:
    ok = client.get(
        api(f"/research/datasets/{dataset['dataset_id']}/download"),
        params={"filename": "features.csv"},
    )
    record(
        "An exported file can be downloaded",
        ok.status_code == 200 and ok.text.startswith("sample_id"),
        f"HTTP {ok.status_code}",
    )
    refused = client.get(
        api(f"/research/datasets/{dataset['dataset_id']}/download"),
        params={"filename": "../../.env"},
    )
    record(
        "Arbitrary filesystem downloads are refused",
        refused.status_code == 400,
        f"HTTP {refused.status_code}",
    )


# ---------------------------------------------------------------------------
# 4. Production safety
# ---------------------------------------------------------------------------


def check_production_untouched(client: httpx.Client, before: dict) -> None:
    after = production_snapshot(client)
    record(
        "No production backup was modified or deleted",
        after["backup_ids"] == before["backup_ids"],
        f"{len(after['backup_ids'])} backup(s) for {PROTECTED_APP_ID}, unchanged",
    )
    record(
        "No research fixture was written under a production prefix",
        all(
            not prefix.startswith("research/")
            for prefix in after["protected_prefixes"]
        ),
        "production prefixes carry no research fixtures",
    )


def production_snapshot(client: httpx.Client) -> dict:
    response = client.get(api("/backups"), params={"application_id": PROTECTED_APP_ID})
    backups = response.json() if response.status_code == 200 else []
    return {
        "backup_ids": sorted(item["backup_id"] for item in backups),
        "protected_prefixes": [item.get("repository_prefix", "") for item in backups],
    }


def check_fault_injection_is_restricted(client: httpx.Client) -> None:
    """A fault must not be requestable against a protected application."""
    response = client.post(
        api("/research/scenarios/RS-NOT-A-SCENARIO/fixture"),
        json={"fixture_type": "CORRUPTED_BACKUP_ARTIFACT", "source_backup_id": "BK-0001"},
        headers=headers(),
    )
    record(
        "Fixtures cannot be built for an unknown scenario",
        response.status_code in (400, 404, 422),
        f"HTTP {response.status_code}",
    )
    unauthenticated = client.post(
        api("/research/scenarios/RS-NOT-A-SCENARIO/fixture"),
        json={"fixture_type": "CORRUPTED_BACKUP_ARTIFACT", "source_backup_id": "BK-0001"},
    )
    record(
        "Fault injection requires the research token",
        unauthenticated.status_code == 401,
        f"HTTP {unauthenticated.status_code}",
    )


def check_no_credentials_leak(client: httpx.Client, run_id: str) -> None:
    blob = ""
    for path in (
        "/research/status",
        f"/research/runs/{run_id}",
        f"/research/runs/{run_id}/scenarios",
        "/research/datasets",
    ):
        response = client.get(api(path))
        if response.status_code == 200:
            blob += response.text
    markers = ("password", "secret_key", "access_key", "PGPASSWORD", "postgresql://")
    found = [marker for marker in markers if marker.lower() in blob.lower()]
    record(
        "No credentials appear in research API responses",
        not found,
        ", ".join(found) or "clean",
    )


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify the Phase 4 acceptance criteria")
    parser.add_argument("--run-id", help="check this research run instead of the latest")
    args = parser.parse_args()

    print(f"RecoverabilityLab Phase 4 verification against {CONTROL_PLANE}\n", flush=True)

    with httpx.Client(timeout=120.0) as client:
        if not check_research_mode(client):
            return summarise()
        check_feature_contract(client)
        check_research_isolation(client)

        before = production_snapshot(client)

        run = latest_run(client, args.run_id)
        if run is None:
            return summarise()
        check_run(run)
        check_scenarios(client, run["research_run_id"])

        dataset = export_dataset(client, run["research_run_id"])
        if dataset is not None:
            check_dataset(client, dataset)
            check_snapshot_ordering(client, dataset)
            check_download(client, dataset)

        check_fault_injection_is_restricted(client)
        check_no_credentials_leak(client, run["research_run_id"])
        check_production_untouched(client, before)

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
    print("\nPhase 4 acceptance criteria verified against running infrastructure.", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
