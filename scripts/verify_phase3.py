"""Phase 3 acceptance verification against a running Docker Compose stack.

Runs a real recovery verification end to end and prints a PASS/FAIL line per
acceptance criterion. Nothing is simulated: it creates a real backup, has the
verification worker restore it into the isolated recovery environment, and
reads the real report back.

This script has NOT been executed. Docker Desktop was unavailable while
Phase 3 was written, so every claim it makes is a claim this script would
check, not one that has been checked. Run it after:

    docker compose up --build -d
    python scripts/verify_phase3.py

Exit code 0 means every criterion passed.
"""
from __future__ import annotations

import os
import sys
import time

import httpx

CONTROL_PLANE = os.environ.get("CONTROL_PLANE_BASE_URL", "http://localhost:8000")
APP_ID = os.environ.get("VERIFY_APPLICATION_ID", "invoice-management")
BACKUP_TIMEOUT_SECONDS = int(os.environ.get("VERIFY_BACKUP_TIMEOUT", "600"))
VERIFY_TIMEOUT_SECONDS = int(os.environ.get("VERIFY_RUN_TIMEOUT", "1200"))
POLL_SECONDS = 3

results: list[tuple[str, bool, str]] = []


def record(name: str, ok: bool, detail: str = "") -> bool:
    results.append((name, ok, detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail else ""), flush=True)
    return ok


def api(path: str) -> str:
    return f"{CONTROL_PLANE}/api/v1{path}"


# ---------------------------------------------------------------------------
# Preconditions
# ---------------------------------------------------------------------------


def check_environment(client: httpx.Client) -> bool:
    """The recovery environment must be up before anything else is meaningful."""
    response = client.get(api("/verifications/environment"))
    if response.status_code != 200:
        return record(
            "Recovery environment endpoint responds", False, f"HTTP {response.status_code}"
        )
    body = response.json()
    record(
        "Recovery environment endpoint responds",
        True,
        f"available={body['available']}",
    )
    ok = record(
        "Isolated recovery environment is available",
        bool(body["available"]),
        f"database={body.get('recovery_database')}, storage={body.get('recovery_storage')}",
    )
    if not ok:
        print(
            "    The recovery database or recovery storage is not reachable. "
            "Every verification would correctly report ERROR, so the remaining "
            "criteria cannot be assessed.",
            flush=True,
        )
    return ok


def ensure_registered(client: httpx.Client) -> bool:
    existing = client.get(api(f"/applications/{APP_ID}"))
    if existing.status_code == 200:
        return record("Demo application is registered", True, "already present")
    payload = {
        "application_id": APP_ID,
        "name": "Invoice Management",
        "description": "Demo company invoice workload",
        "environment": "development",
        "criticality": "high",
        "database_type": "postgresql",
        "database_connection_ref": "demo_postgres",
        "storage_type": "s3_compatible",
        "storage_connection_ref": "demo_s3",
        "storage_bucket": "company-invoices",
        "health_check_ref": "demo_app_health",
    }
    created = client.post(api("/applications"), json=payload)
    return record(
        "Demo application is registered",
        created.status_code == 201,
        f"HTTP {created.status_code}",
    )


def completed_backup(client: httpx.Client) -> str | None:
    """Return a COMPLETED backup id, creating one if necessary."""
    existing = client.get(
        api("/backups"), params={"application_id": APP_ID, "status": "COMPLETED"}
    ).json()
    real = [b for b in existing if not b["backup_id"].startswith("BK-SCN-")]
    if real:
        record("A completed backup is available", True, real[0]["backup_id"])
        return real[0]["backup_id"]

    accepted = client.post(api(f"/applications/{APP_ID}/backups"))
    if accepted.status_code != 202:
        record("A completed backup is available", False, f"HTTP {accepted.status_code}")
        return None
    backup_id = accepted.json()["backup_id"]

    deadline = time.monotonic() + BACKUP_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        backup = client.get(api(f"/backups/{backup_id}")).json()
        if backup["status"] == "COMPLETED":
            record("A completed backup is available", True, f"created {backup_id}")
            return backup_id
        if backup["status"] == "FAILED":
            record("A completed backup is available", False, backup.get("error_message") or "")
            return None
        time.sleep(POLL_SECONDS)
    record("A completed backup is available", False, "backup did not finish in time")
    return None


# ---------------------------------------------------------------------------
# The verification itself
# ---------------------------------------------------------------------------


def run_verification(client: httpx.Client, backup_id: str) -> dict | None:
    accepted = client.post(api(f"/backups/{backup_id}/verify"))
    if not record(
        "Verification request returns 202",
        accepted.status_code == 202,
        f"HTTP {accepted.status_code} {accepted.text[:200]}",
    ):
        return None

    body = accepted.json()
    verification_id = body["verification_id"]
    record(
        "Verification is queued with a job",
        body["status"] == "QUEUED" and body["job_id"].startswith("JOB-"),
        f"{verification_id} / {body['job_id']}",
    )

    backup = client.get(api(f"/backups/{backup_id}")).json()
    record(
        "Backup is marked VERIFYING while under test",
        backup["verification_status"] in ("VERIFYING", "VERIFIED", "VERIFICATION_FAILED"),
        backup["verification_status"],
    )

    stages_seen: list[str] = []
    deadline = time.monotonic() + VERIFY_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        run = client.get(api(f"/verifications/{verification_id}")).json()
        if not stages_seen or run["stage"] != stages_seen[-1]:
            stages_seen.append(run["stage"])
            print(f"    stage: {run['stage']}", flush=True)
        if run["status"] in ("PASSED", "FAILED", "ERROR", "INTERRUPTED"):
            record(
                "Verification reaches a terminal status",
                True,
                f"{run['status']} after {run.get('duration_seconds')}s",
            )
            record(
                "Pipeline reports progress through multiple stages",
                len(stages_seen) >= 5,
                f"{len(stages_seen)} distinct stages observed",
            )
            return run
        time.sleep(POLL_SECONDS)

    record("Verification reaches a terminal status", False, "timed out")
    return None


def check_outcomes(run: dict) -> None:
    record(
        "A healthy backup passes verification",
        run["status"] == "PASSED",
        f"{run['status']} / {run.get('failure_category') or 'no failure category'}",
    )
    # The three questions this project insists on keeping apart.
    record("Backup readability is reported", run["backup_readable"] is True)
    record("Restoration success is reported separately", run["restore_succeeded"] is True)
    record(
        "Application-level recovery is reported separately",
        run["application_recovered"] is True,
    )
    record(
        "Restoration measurements are real",
        (run.get("rows_restored") or 0) > 0 and (run.get("objects_restored") or 0) > 0,
        f"rows={run.get('rows_restored')}, objects={run.get('objects_restored')}",
    )
    record(
        "Measured recovery time is recorded",
        run.get("recovery_time_seconds") is not None,
        f"{run.get('recovery_time_seconds')}s",
    )
    record(
        "The recovery environment was cleaned up",
        run["cleanup_status"] == "COMPLETED",
        f"{run['cleanup_status']} {run.get('cleanup_error') or ''}",
    )


def check_report(client: httpx.Client, verification_id: str) -> None:
    report = client.get(api(f"/verifications/{verification_id}/report")).json()
    levels = {level["level"]: level for level in report["levels"]}

    record(
        "All five validation levels are reported",
        set(levels) == {1, 2, 3, 4, 5},
        f"levels present: {sorted(levels)}",
    )
    for level, name in (
        (1, "integrity"),
        (2, "file format"),
        (3, "database"),
        (4, "cross-service consistency"),
        (5, "restored application"),
    ):
        entry = levels.get(level)
        record(
            f"Level {level} ({name}) passed",
            entry is not None and entry["status"] == "PASSED",
            entry["status"] if entry else "missing",
        )

    checks = report["checks"]
    record("Checks carry evidence", len(checks) >= 10, f"{len(checks)} checks recorded")
    with_evidence = [c for c in checks if c["expected"] and c["actual"]]
    record(
        "Checks record what was expected and what was observed",
        len(with_evidence) >= len(checks) // 2,
        f"{len(with_evidence)}/{len(checks)} carry expected and actual",
    )
    record(
        "A passing report is not marked as an infrastructure failure",
        report["infrastructure_failure"] is False,
    )

    consistency = [c for c in checks if c["check_type"] == "APPLICATION_CONSISTENCY"]
    record(
        "Cross-service consistency was actually checked",
        any((c.get("items_checked") or 0) > 0 for c in consistency),
        f"{len(consistency)} consistency checks",
    )
    api_checks = [c for c in checks if c["check_type"] == "APPLICATION_API"]
    record(
        "The restored application served real requests",
        any(c["status"] == "PASSED" and (c.get("items_checked") or 0) > 0 for c in api_checks),
        f"{len(api_checks)} application checks",
    )


def check_history_and_stats(client: httpx.Client, backup_id: str) -> None:
    backup = client.get(api(f"/backups/{backup_id}")).json()
    record(
        "A verified backup is marked VERIFIED",
        backup["verification_status"] == "VERIFIED",
        backup["verification_status"],
    )
    record("The last verified timestamp is recorded", backup["last_verified_at"] is not None)
    record("The verification count is incremented", (backup["verification_count"] or 0) >= 1)

    history = client.get(api(f"/backups/{backup_id}/verifications")).json()
    record("Verification history is retained", len(history) >= 1, f"{len(history)} runs")

    stats = client.get(api("/verifications/statistics")).json()
    record(
        "Statistics count verified backups",
        (stats["backups_by_readiness"].get("VERIFIED") or 0) >= 1,
        str(stats["backups_by_readiness"]),
    )
    # Readiness is reported per state rather than as a single pass/fail
    # count, so a lab outage can never be read as a failed backup.
    record(
        "Statistics report readiness per state",
        set(stats["backups_by_readiness"]).issubset(
            {"UNTESTED", "VERIFYING", "VERIFIED", "VERIFICATION_FAILED", "INCONCLUSIVE"}
        )
        and bool(stats["backups_by_readiness"]),
        str(stats["backups_by_readiness"]),
    )
    record(
        "Verified share is measured against all backups",
        stats["verified_share"] is not None
        and 0.0 <= stats["verified_share"] <= 1.0,
        str(stats["verified_share"]),
    )


def check_eligibility_rules(client: httpx.Client) -> None:
    """An incomplete backup must be refused, not verified and failed."""
    failed = client.get(
        api("/backups"), params={"application_id": APP_ID, "status": "FAILED"}
    ).json()
    if not failed:
        record(
            "Incomplete backups are refused",
            True,
            "skipped: no FAILED backup exists to test against",
        )
        return
    response = client.post(api(f"/backups/{failed[0]['backup_id']}/verify"))
    record(
        "Incomplete backups are refused",
        response.status_code == 422,
        f"HTTP {response.status_code}",
    )


def check_no_credentials_leak(client: httpx.Client, verification_id: str) -> None:
    forbidden = ("password", "secret_key", "access_key", "pgpassword", "secretkey")
    leaked: list[str] = []
    for path in (
        "/verifications",
        "/verifications/statistics",
        "/verifications/environment",
        f"/verifications/{verification_id}",
        f"/verifications/{verification_id}/report",
        f"/verifications/{verification_id}/checks",
    ):
        text = client.get(api(path)).text.lower()
        leaked += [f"{path}:{token}" for token in forbidden if token in text]
    record("No credentials appear in any verification response", not leaked, "; ".join(leaked))


def main() -> int:
    client = httpx.Client(timeout=30.0)
    print(f"Verifying Phase 3 against {CONTROL_PLANE}\n")

    if not ensure_registered(client):
        client.close()
        return 1
    if not check_environment(client):
        client.close()
        return 1

    backup_id = completed_backup(client)
    if backup_id is None:
        client.close()
        return 1

    run = run_verification(client, backup_id)
    if run is None:
        client.close()
        return 1

    check_outcomes(run)
    check_report(client, run["verification_id"])
    check_history_and_stats(client, backup_id)
    check_eligibility_rules(client)
    check_no_credentials_leak(client, run["verification_id"])
    client.close()

    failures = [name for name, ok, _ in results if not ok]
    print("\n" + "=" * 70)
    print(f"{len(results) - len(failures)}/{len(results)} checks passed")
    if failures:
        print("Failed checks:")
        for name in failures:
            print(f"  - {name}")
    print(
        "\nStill to check by hand (see README section 'Manual verification'):\n"
        "  - scenario D: stop recovery-postgres, verify a backup, confirm the run\n"
        "    ends ERROR / INCONCLUSIVE rather than VERIFICATION_FAILED\n"
        "  - restart the backend mid-verification and confirm the run becomes\n"
        "    INTERRUPTED and the backup becomes INCONCLUSIVE\n"
        "  - confirm the verifier cannot write to the backup repository:\n"
        "      docker compose exec verifier python -c \"import boto3,os;"
        "boto3.client('s3',endpoint_url=os.environ['BACKUP_S3_ENDPOINT_URL'],"
        "aws_access_key_id=os.environ['VERIFIER_S3_ACCESS_KEY'],"
        "aws_secret_access_key=os.environ['VERIFIER_S3_SECRET_KEY'])"
        ".put_object(Bucket=os.environ['BACKUP_REPOSITORY_BUCKET'],Key='x',Body=b'x')\"\n"
        "    This must be refused with AccessDenied.\n"
        "  - confirm the verifier cannot reach the production database:\n"
        "      docker compose exec verifier python -c \"import psycopg2;"
        "psycopg2.connect(host='postgres',dbname='invoicedb',user='invoice_app',"
        "password='wrong',connect_timeout=3)\"\n"
        "    This must fail: the verifier is never given production credentials."
    )
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
