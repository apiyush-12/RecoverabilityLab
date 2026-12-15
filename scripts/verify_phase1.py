"""Phase 1 acceptance verification against the running Docker Compose stack.

Runs the real end-to-end workflow from the host and prints a pass/fail line
for every Phase 1 acceptance criterion it can check. Nothing is simulated: it
calls the live APIs and reads the actual stored PDF objects.

Usage (stack must already be running):
    python scripts/verify_phase1.py
"""
from __future__ import annotations

import os
import sys
from decimal import Decimal

import httpx

CONTROL_PLANE = os.environ.get("CONTROL_PLANE_BASE_URL", "http://localhost:8000")
DEMO_API = os.environ.get("DEMO_API_BASE_URL", "http://localhost:8001")
TEST_APP_ID = "phase1-verify-temp"

results: list[tuple[str, bool, str]] = []


def record(name: str, ok: bool, detail: str = "") -> bool:
    results.append((name, ok, detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail else ""), flush=True)
    return ok


def main() -> int:
    client = httpx.Client(timeout=30.0)

    # 1. Control plane health
    try:
        health = client.get(f"{CONTROL_PLANE}/api/v1/health").json()
        record(
            "Control plane health endpoint responds",
            health.get("status") in ("healthy", "degraded"),
            f"status={health.get('status')}",
        )
    except httpx.HTTPError as exc:
        record("Control plane health endpoint responds", False, str(exc))
        print("\nControl plane unreachable; is the stack running?", file=sys.stderr)
        return 1

    # 2. Infrastructure status covers all five services
    status = client.get(f"{CONTROL_PLANE}/api/v1/system/status").json()
    services = status.get("services", {})
    record(
        "System status reports all five services",
        set(services)
        == {"backend", "control_database", "postgresql", "object_storage", "demo_application"},
        str(services),
    )
    record(
        "PostgreSQL reachable (SELECT 1)",
        services.get("postgresql") == "healthy",
        status.get("details", {}).get("postgresql", {}).get("detail", ""),
    )
    record(
        "Object storage bucket accessible",
        services.get("object_storage") == "healthy",
        status.get("details", {}).get("object_storage", {}).get("detail", ""),
    )
    record(
        "Demo application health reachable",
        services.get("demo_application") == "healthy",
        status.get("details", {}).get("demo_application", {}).get("detail", ""),
    )

    # 3. Seed data
    customers = client.get(f"{DEMO_API}/customers").json()
    orders = client.get(f"{DEMO_API}/orders").json()
    invoices = client.get(f"{DEMO_API}/invoices").json()
    record("At least 10 seeded customers", len(customers) >= 10, f"count={len(customers)}")
    record("At least 20 seeded orders", len(orders) >= 20, f"count={len(orders)}")
    record("At least 20 invoice records", len(invoices) >= 20, f"count={len(invoices)}")
    record(
        "No duplicate customers, invoice numbers or object keys",
        len({c["email"] for c in customers}) == len(customers)
        and len({i["invoice_number"] for i in invoices}) == len(invoices)
        and len({i["file_key"] for i in invoices}) == len(invoices),
    )

    # 4. Every invoice references a real, readable PDF
    bad: list[str] = []
    for invoice in invoices:
        response = client.get(f"{DEMO_API}/invoices/{invoice['id']}/download")
        if response.status_code != 200 or not response.content.startswith(b"%PDF-"):
            bad.append(invoice["invoice_number"])
        elif len(response.content) != invoice["file_size_bytes"]:
            bad.append(f"{invoice['invoice_number']}(size)")
    record(
        "Every invoice record downloads a real PDF object",
        not bad,
        f"problem invoices: {bad}" if bad else f"{len(invoices)} PDFs verified",
    )

    # 5. Creating an order creates an invoice and a PDF
    created = client.post(
        f"{DEMO_API}/orders",
        json={"customer_id": customers[0]["id"], "total_amount": "1234.56", "status": "pending"},
    )
    order_ok = created.status_code == 201 and created.json().get("invoice") is not None
    record("New order creates an invoice record", order_ok, f"HTTP {created.status_code}")
    if order_ok:
        new_invoice = created.json()["invoice"]
        pdf = client.get(f"{DEMO_API}/invoices/{new_invoice['id']}/download")
        record(
            "New order's PDF is stored and downloadable",
            pdf.status_code == 200 and pdf.content.startswith(b"%PDF-"),
            f"{len(pdf.content)} bytes, key={new_invoice['file_key']}",
        )
        record(
            "Order total persisted with decimal precision",
            Decimal(created.json()["total_amount"]) == Decimal("1234.56"),
        )

    # 6. Application registration lifecycle through the real API
    client.delete(f"{CONTROL_PLANE}/api/v1/applications/{TEST_APP_ID}")
    payload = {
        "application_id": TEST_APP_ID,
        "name": "Phase 1 verification app",
        "description": "Temporary registration created by verify_phase1.py",
        "environment": "development",
        "criticality": "low",
        "database_type": "postgresql",
        "database_connection_ref": "demo_postgres",
        "storage_type": "s3_compatible",
        "storage_connection_ref": "demo_s3",
        "storage_bucket": "company-invoices",
        "health_check_ref": "demo_app_health",
    }
    registration = client.post(f"{CONTROL_PLANE}/api/v1/applications", json=payload)
    record("Application can be registered", registration.status_code == 201, registration.text[:160])

    test = client.post(f"{CONTROL_PLANE}/api/v1/applications/{TEST_APP_ID}/test-connection").json()
    record(
        "Connection test reflects real database and storage status",
        test.get("overall_status") == "healthy",
        str({c["name"]: c["status"] for c in test.get("checks", [])}),
    )

    body = client.get(f"{CONTROL_PLANE}/api/v1/applications").text
    leaked = [
        value
        for value in (
            os.environ.get("POSTGRES_PASSWORD"),
            os.environ.get("S3_SECRET_KEY"),
            os.environ.get("S3_ACCESS_KEY"),
        )
        if value and value in body
    ]
    record("No credentials returned by the applications API", not leaked)

    # 7. Deleting a registration leaves company data untouched
    invoices_before = len(invoices)
    customers_before = len(customers)
    deleted = client.delete(f"{CONTROL_PLANE}/api/v1/applications/{TEST_APP_ID}")
    record("Registration can be removed", deleted.status_code == 204)
    record(
        "Company data survives registration removal",
        len(client.get(f"{DEMO_API}/customers").json()) == customers_before
        and len(client.get(f"{DEMO_API}/invoices").json()) >= invoices_before,
    )

    client.close()

    failures = [name for name, ok, _ in results if not ok]
    print("\n" + "=" * 70)
    print(f"{len(results) - len(failures)}/{len(results)} checks passed")
    if failures:
        print("Failed checks:")
        for name in failures:
            print(f"  - {name}")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
