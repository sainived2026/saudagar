"""GST invoice PDF — reusable reportlab Platypus layout (§9).

Field order per the build prompt: shop header (name, GSTIN, address) —
invoice number + date/time — customer — line-item table (description, HSN,
qty+unit, MRP, taxable, CGST%/₹, SGST%/₹, line total) — summary block
(subtotal taxable, CGST, SGST, round-off, grand total) — payment mode + ref.

Amounts are printed as "Rs." because the core-14 PDF fonts have no rupee
glyph; swapping in a Unicode TTF is a cosmetic upgrade, not a data change.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from reportlab.lib import colors
from reportlab.lib.enums import TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

_styles = getSampleStyleSheet()
_H1 = ParagraphStyle("ShopName", parent=_styles["Title"], fontSize=16, spaceAfter=2)
_SUB = ParagraphStyle("ShopSub", parent=_styles["Normal"], fontSize=9,
                      textColor=colors.HexColor("#444444"), spaceAfter=1)
_LBL = ParagraphStyle("Label", parent=_styles["Normal"], fontSize=9)
_RIGHT = ParagraphStyle("Right", parent=_styles["Normal"], fontSize=9, alignment=TA_RIGHT)
_CELL = ParagraphStyle("Cell", parent=_styles["Normal"], fontSize=8, leading=10)


def _money(value: float) -> str:
    return f"Rs. {value:,.2f}"


def _qty(value: float) -> str:
    return f"{value:g}"


def build_invoice_pdf(shop: dict[str, Any], bill: dict[str, Any], out_dir: str | Path) -> str:
    """Render one finalized bill to a PDF file; returns the file path."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"invoice_{bill['invoice_no']:05d}.pdf"

    doc = SimpleDocTemplate(
        str(path), pagesize=A4,
        leftMargin=14 * mm, rightMargin=14 * mm, topMargin=14 * mm, bottomMargin=14 * mm,
        title=f"Tax Invoice #{bill['invoice_no']} — {shop['name']}",
    )
    story = []

    # --- Shop header -------------------------------------------------------
    story.append(Paragraph(shop["name"], _H1))
    if shop.get("gstin"):
        story.append(Paragraph(f"GSTIN: {shop['gstin']}", _SUB))
    if shop.get("address"):
        story.append(Paragraph(shop["address"], _SUB))
    story.append(Spacer(1, 4 * mm))

    # --- Invoice number, date/time, customer -------------------------------
    created = bill["created_at"]
    try:
        tz = ZoneInfo("Asia/Kolkata")
        local = datetime.fromisoformat(created).astimezone(tz)
        created_str = local.strftime("%d %b %Y, %I:%M %p IST")
    except ValueError:
        created_str = created
    meta = Table(
        [
            [Paragraph("<b>TAX INVOICE</b>", _LBL),
             Paragraph(f"Invoice No: <b>{bill['invoice_no']}</b>", _RIGHT)],
            [Paragraph(f"Customer: <b>{bill.get('customer_name') or 'Walk-in'}</b>", _LBL),
             Paragraph(f"Date: {created_str}", _RIGHT)],
        ],
        colWidths=[95 * mm, 87 * mm],
    )
    meta.setStyle(TableStyle([
        ("LINEBELOW", (0, -1), (-1, -1), 0.5, colors.HexColor("#999999")),
        ("BOTTOMPADDING", (0, -1), (-1, -1), 4),
    ]))
    story.append(meta)
    story.append(Spacer(1, 3 * mm))

    # --- Line items --------------------------------------------------------
    header = ["#", "Description", "HSN", "Qty", "MRP", "Taxable",
              "CGST %", "CGST", "SGST %", "SGST", "Total"]
    rows = [header]
    for idx, item in enumerate(bill["items"], start=1):
        half_rate = item["gst_rate"] / 2
        rows.append([
            str(idx),
            Paragraph(item["name"], _CELL),
            item["hsn_code"],
            f"{_qty(item['qty'])} {item['unit']}",
            f"{item['mrp']:,.2f}",
            f"{item['taxable_value']:,.2f}",
            f"{half_rate:g}%",
            f"{item['cgst']:,.2f}",
            f"{half_rate:g}%",
            f"{item['sgst']:,.2f}",
            f"{item['line_total']:,.2f}",
        ])
    items_table = Table(
        rows,
        colWidths=[8 * mm, 42 * mm, 14 * mm, 18 * mm, 16 * mm, 18 * mm,
                   13 * mm, 15 * mm, 13 * mm, 15 * mm, 18 * mm],
        repeatRows=1,
    )
    items_table.setStyle(TableStyle([
        ("FONTSIZE", (0, 0), (-1, -1), 8),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#efefef")),
        ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#bbbbbb")),
        ("ALIGN", (3, 1), (-1, -1), "RIGHT"),
        ("ALIGN", (0, 0), (0, -1), "CENTER"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
    ]))
    story.append(items_table)
    story.append(Spacer(1, 4 * mm))

    # --- Summary block -----------------------------------------------------
    summary_rows = [
        ["Subtotal (taxable value)", _money(bill["subtotal_taxable"])],
        ["Total CGST", _money(bill["total_cgst"])],
        ["Total SGST", _money(bill["total_sgst"])],
        ["Round-off", f"Rs. {bill['round_off']:+,.2f}"],
        ["Grand Total", _money(bill["grand_total"])],
    ]
    summary = Table(summary_rows, colWidths=[132 * mm, 50 * mm])
    summary.setStyle(TableStyle([
        ("FONTSIZE", (0, 0), (-1, -1), 9),
        ("ALIGN", (1, 0), (1, -1), "RIGHT"),
        ("FONTNAME", (0, -1), (-1, -1), "Helvetica-Bold"),
        ("LINEABOVE", (0, -1), (-1, -1), 0.8, colors.black),
        ("TOPPADDING", (0, 0), (-1, -1), 2),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
    ]))
    story.append(summary)
    story.append(Spacer(1, 4 * mm))

    # --- Payment -----------------------------------------------------------
    payment = f"Payment mode: <b>{bill['payment_mode'].upper()}</b>"
    if bill.get("payment_ref"):
        payment += f" &nbsp;&nbsp; Ref: {bill['payment_ref']}"
    story.append(Paragraph(payment, _LBL))
    story.append(Spacer(1, 6 * mm))
    story.append(Paragraph(
        "This is a computer-generated invoice. CGST + SGST charged under "
        "intra-state supply; MRP is inclusive of GST.", _SUB))

    doc.build(story)
    return str(path)
