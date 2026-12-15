"""End-to-end checks against the running demo invoice application."""
from __future__ import annotations

import io
from decimal import Decimal

import pytest
from pypdf import PdfReader


def test_health_reports_real_dependencies(api) -> None:
    body = api.get("/health").json()
    assert body["service"] == "demo-invoice-api"
    assert body["checks"]["postgresql"] == "healthy"
    assert body["checks"]["object_storage"] == "healthy"
    assert body["status"] == "healthy"


def test_seed_data_present_and_unique(api) -> None:
    customers = api.get("/customers").json()
    orders = api.get("/orders").json()
    invoices = api.get("/invoices").json()

    assert len(customers) >= 10
    assert len(orders) >= 20
    assert len(invoices) >= 20

    assert len({c["email"] for c in customers}) == len(customers)
    assert len({i["invoice_number"] for i in invoices}) == len(invoices)
    assert len({i["file_key"] for i in invoices}) == len(invoices)
    assert len({i["order_id"] for i in invoices}) == len(invoices)


def test_every_invoice_downloads_a_real_pdf(api) -> None:
    invoices = api.get("/invoices").json()
    assert invoices, "no invoices returned"
    for invoice in invoices:
        response = api.get(f"/invoices/{invoice['id']}/download")
        assert response.status_code == 200, invoice["invoice_number"]
        content = response.content
        assert content.startswith(b"%PDF-"), invoice["invoice_number"]
        assert len(content) == invoice["file_size_bytes"]
        reader = PdfReader(io.BytesIO(content))
        text = "".join(page.extract_text() or "" for page in reader.pages)
        assert invoice["invoice_number"] in text


def test_order_detail_includes_customer_and_invoice(api) -> None:
    order_id = api.get("/orders").json()[0]["id"]
    detail = api.get(f"/orders/{order_id}").json()
    assert detail["customer"]["id"] == detail["customer_id"]
    assert detail["invoice"] is not None
    assert detail["invoice"]["order_id"] == order_id


def test_creating_an_order_creates_invoice_and_pdf(api) -> None:
    customer_id = api.get("/customers").json()[0]["id"]
    before = len(api.get("/orders").json())

    created = api.post(
        "/orders", json={"customer_id": customer_id, "total_amount": "432.10", "status": "pending"}
    )
    assert created.status_code == 201, created.text
    body = created.json()
    invoice = body["invoice"]
    assert invoice is not None
    assert Decimal(body["total_amount"]) == Decimal("432.10")

    assert len(api.get("/orders").json()) == before + 1

    download = api.get(f"/invoices/{invoice['id']}/download")
    assert download.status_code == 200
    assert download.content.startswith(b"%PDF-")
    assert len(download.content) == invoice["file_size_bytes"]
    text = "".join(
        page.extract_text() or "" for page in PdfReader(io.BytesIO(download.content)).pages
    )
    assert invoice["invoice_number"] in text
    assert "432.10" in text


@pytest.mark.parametrize(
    "payload,expected",
    [
        ({"customer_id": 999999, "total_amount": "10.00"}, 422),
        ({"customer_id": 1, "total_amount": "-5.00"}, 422),
        ({"customer_id": 1, "total_amount": "10.00", "status": "not-a-status"}, 422),
        ({"total_amount": "10.00"}, 422),
    ],
)
def test_invalid_order_payloads_are_rejected(api, payload, expected) -> None:
    assert api.post("/orders", json=payload).status_code == expected


def test_unknown_resources_return_404(api) -> None:
    assert api.get("/orders/999999").status_code == 404
    assert api.get("/invoices/999999").status_code == 404
    assert api.get("/invoices/999999/download").status_code == 404
