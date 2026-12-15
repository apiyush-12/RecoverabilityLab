"""Synthetic invoice documents for research workloads.

The demonstration application's own renderer is used for the default case,
so research invoices are the same kind of document the verification worker
already knows how to validate. A second renderer exists only because the
dataset needs *size variation*: a workload whose documents are all 3 KB
cannot show whether an unusually large backup is a risk signal or just a
busy month, and that question is one of the things this research is for.

The oversized variant is a real, multi-page, parseable PDF, not a padded
one. Appending filler bytes after ``%%EOF`` would produce a file that some
parsers accept and others reject, and level 2 of the verification would then
be measuring the parser rather than the backup.
"""
from __future__ import annotations

import io
import random
from datetime import datetime
from decimal import Decimal

from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer

# Fictional line-item wording. Every name, address and amount in a research
# workload is invented; none of it describes a real customer or transaction.
LINE_ITEMS = (
    "Structural fastener assortment",
    "Hydraulic coupling set",
    "Precision bearing housing",
    "Thermal insulation panel",
    "Composite bracket, left hand",
    "Composite bracket, right hand",
    "Calibration service, on site",
    "Replacement gasket kit",
    "Machined spacer, grade 2",
    "Protective coating, 5 litre",
)


def render_standard_invoice(
    *,
    invoice_number: str,
    order_id: int,
    order_status: str,
    order_created_at: datetime,
    customer_name: str,
    customer_email: str,
    total_amount: Decimal,
) -> bytes:
    """Render using the demonstration application's own PDF code."""
    from app.pdf import render_invoice_pdf

    return render_invoice_pdf(
        invoice_number=invoice_number,
        order_id=order_id,
        order_status=order_status,
        order_created_at=order_created_at,
        customer_name=customer_name,
        customer_email=customer_email,
        total_amount=total_amount,
    )


def render_sized_invoice(
    *,
    invoice_number: str,
    order_id: int,
    customer_name: str,
    total_amount: Decimal,
    target_kb: int,
    seed: int,
) -> bytes:
    """Render a valid invoice of roughly ``target_kb`` kilobytes.

    Content is added until the rendered document reaches the target, so the
    size varies by actual document content rather than by padding. The
    result is deterministic for a given seed, which is what makes a research
    run reproducible.
    """
    rng = random.Random(seed)
    styles = getSampleStyleSheet()
    target_bytes = max(1, target_kb) * 1024

    body: list[str] = []
    rendered = b""
    # Grow geometrically, then stop at the first size that meets the target.
    # Bounded so a pathological target cannot spin.
    for _ in range(40):
        rendered = _build(invoice_number, order_id, customer_name, total_amount, body, styles)
        if len(rendered) >= target_bytes:
            break
        shortfall = target_bytes - len(rendered)
        # Roughly 80 bytes of output per line of text, measured empirically
        # against this template; an underestimate simply costs another pass.
        for _ in range(max(4, shortfall // 80)):
            item = LINE_ITEMS[rng.randrange(len(LINE_ITEMS))]
            quantity = rng.randint(1, 40)
            unit = rng.randint(5, 900)
            body.append(
                f"{len(body) + 1:04d} &nbsp; {item} &nbsp; qty {quantity} "
                f"&nbsp; unit {unit}.00 &nbsp; line {quantity * unit}.00"
            )
    return rendered


def _build(
    invoice_number: str,
    order_id: int,
    customer_name: str,
    total_amount: Decimal,
    body: list[str],
    styles,
) -> bytes:
    from app.pdf import COMPANY_ADDRESS, COMPANY_NAME

    buffer = io.BytesIO()
    document = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        title=f"Invoice {invoice_number}",
        author=COMPANY_NAME,
        subject=f"Research invoice for order {order_id}",
        leftMargin=20 * mm,
        rightMargin=20 * mm,
        topMargin=20 * mm,
        bottomMargin=20 * mm,
    )
    story = [
        Paragraph(COMPANY_NAME, styles["Title"]),
        Paragraph(COMPANY_ADDRESS, styles["Normal"]),
        Spacer(1, 6 * mm),
        Paragraph(f"Invoice {invoice_number}", styles["Heading1"]),
        Paragraph(f"Billed to {customer_name}", styles["Normal"]),
        Paragraph(f"Order {order_id}; total due {total_amount:,.2f} USD", styles["Normal"]),
        Spacer(1, 6 * mm),
        Paragraph("Itemised detail", styles["Heading2"]),
    ]
    for index, line in enumerate(body):
        story.append(Paragraph(line, styles["Normal"]))
        # Page breaks keep a large document structurally realistic rather
        # than one impossibly long page.
        if index and index % 45 == 0:
            story.append(PageBreak())
    story += [
        Spacer(1, 6 * mm),
        Paragraph(
            "Synthetic research data generated by RecoverabilityLab. All names, "
            "addresses, line items and amounts are fictional.",
            styles["Italic"],
        ),
    ]
    document.build(story)
    return buffer.getvalue()


def invalid_pdf_bytes(invoice_number: str, *, size_bytes: int = 4096) -> bytes:
    """Structurally invalid content that still begins with the PDF header.

    The header matters: a file that fails on its magic bytes is caught by a
    trivial check. This one looks like a PDF to anything that only sniffs
    the first five bytes, and fails only when something actually tries to
    parse it -- which is the distinction level 2 of the verification exists
    to draw.

    The content is inert text. No executable, macro or active content of any
    kind is produced anywhere in this project.
    """
    header = b"%PDF-1.7\n"
    note = (
        f"% RecoverabilityLab research fixture for {invoice_number}.\n"
        "% Deliberately malformed: the cross-reference table and trailer are "
        "absent, so this file cannot be parsed as a PDF document.\n"
        "% It contains no executable or active content.\n"
    ).encode("utf-8")
    filler = b"% " + b"0123456789abcdef" * 64 + b"\n"
    body = bytearray(header + note)
    while len(body) < size_bytes:
        body.extend(filler)
    return bytes(body[:size_bytes])


__all__ = [
    "LINE_ITEMS",
    "invalid_pdf_bytes",
    "render_sized_invoice",
    "render_standard_invoice",
]
