"""Phase 6 acceptance verification against a running Docker Compose stack.

Checks the verification scheduler end to end against the real control
plane and the real recovery worker: candidate discovery, an explicit
fallback plan while no model is active, budget-respecting selection,
approval and reservation, real dispatch through the isolated recovery
environment, measured durations, outcome recording and plan history. With
``--expect-model`` it additionally requires an ML-ranked plan.

This script has NOT been executed. Docker Desktop was unavailable while
Phase 6 was written, so every line below is a claim this script would
check, not one that has been checked.

Run it with at least one completed backup in place:

    # bash
    docker compose up --build -d
    curl -X POST http://localhost:8000/api/v1/applications/invoice-management/backups \\
         -H 'Content-Type: application/json' -d '{"backup_type": "FULL"}'
    python scripts/verify_phase6.py

    # PowerShell
    docker compose up --build -d
    Invoke-RestMethod -Method Post `
        -Uri http://localhost:8000/api/v1/applications/invoice-management/backups `
        -ContentType 'application/json' -Body '{"backup_type": "FULL"}'
    python scripts/verify_phase6.py

Options:
    --budget SECONDS       plan budget (default 3600)
    --max-tests N          plan test limit (default 2)
    --timeout SECONDS      how long to wait for execution (default 3600)
    --expect-model         require an active research model and an ML plan
    --no-execute           stop after approval; do not dispatch verifications

Exit code 0 means every criterion passed.
"""
from __future__ import annotations

import argparse
import os
import sys
import time

import httpx

CONTROL_PLANE = os.environ.get("CONTROL_PLANE_BASE_URL", "http://localhost:8000")
TERMINAL = {"COMPLETED", "PARTIALLY_COMPLETED", "FAILED", "CANCELLED"}

results: list[tuple[str, bool, str]] = []


def record(name: str, ok: bool, detail: str = "") -> bool:
    results.append((name, ok, detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" - {detail}" if detail else ""),
          flush=True)
    return ok


def note(message: str) -> None:
    print(f"    {message}", flush=True)


def api(path: str) -> str:
    return f"{CONTROL_PLANE}/api/v1{path}"


def check_status(client: httpx.Client, expect_model: bool) -> dict | None:
    try:
        response = client.get(api("/scheduling/status"))
    except httpx.HTTPError as exc:
        record("Scheduling status reachable", False, str(exc))
        return None
    if not record("Scheduling status reachable", response.status_code == 200,
                  f"HTTP {response.status_code}"):
        return None
    status = response.json()
    record("Verification scheduler thread enabled", status["verification_scheduler_enabled"])
    record("Automatic execution disabled by default",
           status["automatic_execution_allowed"] is False)
    if expect_model:
        record("An operational research model is active", status["model_status"] == "AVAILABLE",
               str(status.get("model_unavailable_reason")))
    else:
        note(f"Model status: {status['model_status']} ({status.get('model_unavailable_reason')})")
    return status


def check_candidates(client: httpx.Client) -> dict:
    body = client.get(api("/scheduling/candidates")).json()
    record("At least one completed backup is an eligible candidate", body["eligible_count"] >= 1,
           f"{body['eligible_count']} eligible, {body['excluded_count']} excluded")
    record("Every excluded candidate carries a reason",
           all(c["exclusion_reasons"] for c in body["excluded"]))
    record("No research fixture is eligible",
           not any(c["backup_id"].startswith("BK-RSC-") for c in body["eligible"]))
    record("Every eligible candidate has a positive cost estimate",
           all((c["estimated_cost_seconds"] or 0) > 0 for c in body["eligible"]))
    return body


def create_plan(client: httpx.Client, budget: int, max_tests: int, expect_model: bool) -> dict:
    response = client.post(api("/scheduling/plans"), json={
        "scheduling_strategy": "UNCERTAINTY_AWARE",
        "verification_budget_seconds": budget,
        "maximum_tests_per_plan": max_tests,
    })
    record("Plan generated as a DRAFT", response.status_code == 201
           and response.json()["status"] == "DRAFT", f"HTTP {response.status_code}")
    plan = response.json()
    record("Estimated plan cost respects the budget",
           plan["estimated_used_seconds"] <= plan["budget_seconds"],
           f"{plan['estimated_used_seconds']}s of {plan['budget_seconds']}s")
    record("Selected count respects the test limit", plan["selected_count"] <= max_tests)
    if expect_model:
        record("Plan was ranked by the model", plan["ai_assisted"] and not plan["fallback_used"],
               f"actual strategy {plan['actual_strategy']}")
    elif plan["model_status"] != "AVAILABLE":
        record("Fallback is explicit without a model",
               plan["fallback_used"] and plan["actual_strategy"] == "RULE_BASED"
               and not plan["ai_assisted"], str(plan["fallback_reason"]))
    items = client.get(api(f"/scheduling/plans/{plan['plan_id']}/items")).json()["items"]
    if not plan["ai_assisted"]:
        record("A fallback plan stores no failure probabilities",
               all(i["failure_probability"] is None for i in items))
    record("Every decision has an explanation",
           all(i["explanation"].get("reasons") for i in items))
    return plan


def execute(client: httpx.Client, plan: dict, timeout: int) -> dict | None:
    plan_id = plan["plan_id"]
    if plan["selected_count"] == 0:
        record("Plan selected at least one backup", False, "nothing to execute")
        return None
    approved = client.post(api(f"/scheduling/plans/{plan_id}/approve"))
    record("Plan approved", approved.status_code == 200, f"HTTP {approved.status_code}")
    duplicate = client.post(api(f"/scheduling/plans/{plan_id}/approve"))
    record("A second approval is refused", duplicate.status_code == 409)
    started = client.post(api(f"/scheduling/plans/{plan_id}/execute"))
    record("Execution accepted asynchronously", started.status_code == 202)

    deadline = time.monotonic() + timeout
    current = started.json()
    while time.monotonic() < deadline:
        current = client.get(api(f"/scheduling/plans/{plan_id}")).json()
        note(f"{current['status']}: {current['completed_count']} completed, "
             f"{current['actual_consumed_seconds']}s consumed")
        if current["status"] in TERMINAL:
            break
        time.sleep(15)
    record("Plan reached a terminal status", current["status"] in TERMINAL, current["status"])
    return current


def check_outcomes(client: httpx.Client, plan: dict) -> None:
    plan_id = plan["plan_id"]
    items = client.get(api(f"/scheduling/plans/{plan_id}/items"),
                       params={"decision": "SELECTED"}).json()["items"]
    executed = [i for i in items if i["execution_status"] == "COMPLETED"]
    record("At least one selected backup was actually verified", bool(executed))
    record("Every executed item links a real verification run",
           all(client.get(api(f"/verifications/{i['verification_id']}")).status_code == 200
               for i in executed))
    record("Every executed item records a measured duration",
           all((i["actual_cost_seconds"] or 0) > 0 for i in executed))
    record("No reservation outlives a finished item",
           not any(i["reservation_active"] for i in executed))
    for item in executed:
        run = client.get(api(f"/verifications/{item['verification_id']}")).json()
        record(f"Outcome of {item['backup_id']} matches its verification run",
               run["status"] == item["verification_outcome"], run["status"])
    report = client.get(api(f"/scheduling/plans/{plan_id}/report")).json()
    budget = report["budget"]
    record("Report shows planned and actual budget",
           budget["actual_consumed_seconds"] is not None,
           f"estimated {budget['estimated_selected_seconds']}s, actual "
           f"{budget['actual_consumed_seconds']}s, overrun {budget['budget_overrun_seconds']}s")
    history = client.get(api("/scheduling/plans")).json()
    record("Plan appears in execution history", any(p["plan_id"] == plan_id for p in history))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--budget", type=int, default=3600)
    parser.add_argument("--max-tests", type=int, default=2)
    parser.add_argument("--timeout", type=int, default=3600)
    parser.add_argument("--expect-model", action="store_true")
    parser.add_argument("--no-execute", action="store_true")
    args = parser.parse_args()

    with httpx.Client(timeout=30) as client:
        status = check_status(client, args.expect_model)
        if status is None:
            return 1
        candidates = check_candidates(client)
        if candidates["eligible_count"] == 0:
            note("No eligible backup; create a backup first.")
        else:
            plan = create_plan(client, args.budget, args.max_tests, args.expect_model)
            if not args.no_execute:
                finished = execute(client, plan, args.timeout)
                if finished is not None:
                    check_outcomes(client, finished)

    failed = [name for name, ok, _ in results if not ok]
    print(f"\n{len(results) - len(failed)} passed, {len(failed)} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
