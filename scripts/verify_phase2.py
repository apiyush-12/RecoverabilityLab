"""Phase 2 acceptance verification against a running Docker Compose stack.

Runs the real backup workflow end to end and prints a PASS/FAIL line per
acceptance criterion. Nothing is simulated: it triggers a real backup, waits
for the real job, and reads the real manifest and checksums back out of the
repository.

This script has NOT been executed yet — Docker was unavailable when Phase 2
was written. Run it after `docker compose up --build -d`:

    python scripts/verify_phase2.py
"""
from __future__ import annotations

import os
import sys
import time

import httpx

CONTROL_PLANE = os.environ.get("CONTROL_PLANE_BASE_URL", "http://localhost:8000")
DEMO_API = os.environ.get("DEMO_API_BASE_URL", "http://localhost:8001")
APP_ID = os.environ.get("VERIFY_APPLICATION_ID", "invoice-management")
JOB_TIMEOUT_SECONDS = int(os.environ.get("VERIFY_JOB_TIMEOUT", "600"))

results: list[tuple[str, bool, str]] = []


def record(name: str, ok: bool, detail: str = "") -> bool:
    results.append((name, ok, detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail else ""), flush=True)
    return ok


def ensure_registered(client: httpx.Client) -> bool:
    """Register the demo application if it is not already registered."""
    existing = client.get(f"{CONTROL_PLANE}/api/v1/applications/{APP_ID}")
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
    created = client.post(f"{CONTROL_PLANE}/api/v1/applications", json=payload)
    return record(
        "Demo application is registered", created.status_code == 201, created.text[:160]
    )


def wait_for_job(client: httpx.Client, job_id: str) -> dict:
    """Poll the job until it reaches a terminal state."""
    deadline = time.time() + JOB_TIMEOUT_SECONDS
    stages_seen: list[str] = []
    job: dict = {}
    while time.time() < deadline:
        job = client.get(f"{CONTROL_PLANE}/api/v1/jobs/{job_id}").json()
        if job["stage"] not in stages_seen:
            stages_seen.append(job["stage"])
            print(f"       stage: {job['stage']}", flush=True)
        if job["state"] in ("SUCCEEDED", "FAILED", "INTERRUPTED"):
            job["_stages_seen"] = stages_seen
            return job
        time.sleep(2)
    job["_stages_seen"] = stages_seen
    job["state"] = "TIMEOUT"
    return job


def main() -> int:
    client = httpx.Client(timeout=60.0)

    # 1-3. Environment and seed data ---------------------------------------
    try:
        status = client.get(f"{CONTROL_PLANE}/api/v1/system/status").json()
    except httpx.HTTPError as exc:
        record("Control plane reachable", False, str(exc))
        print("\nIs the stack running? `docker compose up --build -d`", file=sys.stderr)
        return 1
    record(
        "All infrastructure services healthy",
        status.get("overall_status") == "healthy",
        str(status.get("services")),
    )

    invoices = client.get(f"{DEMO_API}/invoices").json()
    record("Seeded invoice objects exist", len(invoices) >= 20, f"count={len(invoices)}")

    if not ensure_registered(client):
        return 1

    # 4-5. Trigger a backup and watch real progress ------------------------
    accepted = client.post(f"{CONTROL_PLANE}/api/v1/applications/{APP_ID}/backups")
    if not record(
        "Manual backup accepted with HTTP 202",
        accepted.status_code == 202,
        f"HTTP {accepted.status_code} {accepted.text[:120]}",
    ):
        return 1
    body = accepted.json()
    backup_id, job_id = body["backup_id"], body["job_id"]
    print(f"       backup={backup_id} job={job_id}", flush=True)

    job = wait_for_job(client, job_id)
    record("Backup job finished successfully", job["state"] == "SUCCEEDED", f"state={job['state']}")
    record(
        "Job reported real progress stages",
        {"BACKING_UP_DATABASE", "BACKING_UP_OBJECTS", "GENERATING_MANIFEST"}.issubset(
            set(job.get("_stages_seen", []))
        ),
        str(job.get("_stages_seen")),
    )

    backup = client.get(f"{CONTROL_PLANE}/api/v1/backups/{backup_id}").json()
    record("Backup status is COMPLETED", backup["status"] == "COMPLETED", backup["status"])

    # 6-9. Verify the stored package ---------------------------------------
    record(
        "Database archive recorded with a real size and digest",
        bool(backup["database_size_bytes"]) and len(backup["database_sha256"] or "") == 64,
        f"{backup['database_size_bytes']} bytes",
    )
    record(
        "All invoice objects were backed up",
        backup["file_count"] >= len(invoices),
        f"file_count={backup['file_count']} vs {len(invoices)} invoices",
    )

    manifest_response = client.get(f"{CONTROL_PLANE}/api/v1/backups/{backup_id}/manifest")
    if not record(
        "manifest.json and checksums.json are stored",
        manifest_response.status_code == 200,
        f"HTTP {manifest_response.status_code}",
    ):
        return 1
    payload = manifest_response.json()
    manifest, checksums = payload["manifest"], payload["checksums"]
    record("checksums.json is present", checksums is not None)

    record(
        "Manifest values match the recorded artifacts",
        manifest["database"]["sha256"] == backup["database_sha256"]
        and manifest["database"]["size_bytes"] == backup["database_size_bytes"]
        and manifest["statistics"]["file_count"] == backup["file_count"],
        f"manifest file_count={manifest['statistics']['file_count']}",
    )
    record(
        "Every manifest object carries a 64-character SHA-256",
        all(len(entry["sha256"]) == 64 for entry in manifest["objects"]),
    )
    record(
        "Checksums document covers every object",
        set(checksums["objects"]) == {entry["source_key"] for entry in manifest["objects"]},
    )
    record(
        "Manifest contains no credentials",
        not any(
            token in manifest_response.text.lower()
            for token in ("password", "secret_key", "access_key")
        ),
    )

    # 10. Application writes resumed ---------------------------------------
    customers = client.get(f"{DEMO_API}/customers").json()
    new_order = client.post(
        f"{DEMO_API}/orders",
        json={"customer_id": customers[0]["id"], "total_amount": "77.00", "status": "pending"},
    )
    record(
        "Application writes resumed after the backup",
        new_order.status_code == 201,
        f"HTTP {new_order.status_code}",
    )

    # 14. Verification status stays UNTESTED --------------------------------
    record(
        "Verification status remains UNTESTED",
        backup["verification_status"] == "UNTESTED",
        backup["verification_status"],
    )

    # Concurrency guard ------------------------------------------------------
    first = client.post(f"{CONTROL_PLANE}/api/v1/applications/{APP_ID}/backups")
    second = client.post(f"{CONTROL_PLANE}/api/v1/applications/{APP_ID}/backups")
    record(
        "Overlapping backups are prevented",
        first.status_code == 202 and second.status_code == 409,
        f"first={first.status_code} second={second.status_code}",
    )
    if first.status_code == 202:
        wait_for_job(client, first.json()["job_id"])

    # Statistics --------------------------------------------------------------
    stats = client.get(f"{CONTROL_PLANE}/api/v1/backups/statistics").json()
    record(
        "Statistics report real counts",
        stats["total_backups"] >= 1 and stats["completed_backups"] >= 1,
        str({k: stats[k] for k in ("total_backups", "completed_backups", "failed_backups")}),
    )
    record("Statistics report nothing verified yet", stats["verified_backups"] == 0)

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
        "  - metadata persists across `docker compose restart backend`\n"
        "  - a scheduled backup fires from a saved policy\n"
        "  - stopping seaweedfs produces a real FAILED backup"
    )
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
