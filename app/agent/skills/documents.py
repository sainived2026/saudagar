"""Documents skill: real artifacts generated from live DB data at request time
(§6.8) — never a canned template with placeholder numbers."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from app.agent.errors import ValidationError
from app.agent.skills import analytics, billing, inventory, khata
from app.db.connection import _REPO_ROOT
from app.db.shops import get_shop


def _out_dir() -> Path:
    return Path(os.environ.get("SAUDAGAR_DOC_DIR", str(_REPO_ROOT / "var" / "documents")))


async def generate_invoice_pdf(db_path: str, shop_id: str, bill_ref: str) -> dict[str, Any]:
    """Render a finalized bill ('latest', invoice number, or bill id) to PDF."""
    from app.documents.invoice_pdf import build_invoice_pdf

    shop = await get_shop(db_path, shop_id)
    if shop is None:
        raise ValidationError("Shop not found.")
    bill = await billing.get_bill(db_path, shop_id, bill_ref)
    path = build_invoice_pdf(shop, bill, _out_dir())
    return {
        "file_path": path,
        "invoice_no": bill["invoice_no"],
        "grand_total": bill["grand_total"],
        "customer_name": bill["customer_name"],
    }


async def generate_analysis_deck(
    db_path: str,
    shop_id: str,
    start_date: str,
    end_date: str,
    insights: list[str],
) -> dict[str, Any]:
    """Build the 8-slide PPTX from live aggregates. `insights` must be 3-5
    bullets the agent derived from the numbers it just fetched — the deck
    builder never invents narrative."""
    from app.documents.deck_builder import build_analysis_deck

    if not insights or len([i for i in insights if str(i).strip()]) < 3:
        raise ValidationError(
            "Provide 3-5 insight bullets derived from the actual numbers "
            "(call get_sales_summary / get_gst_collected / list_low_stock / "
            "list_khata_customers_with_balance first, then reason over them)."
        )
    shop = await get_shop(db_path, shop_id)
    if shop is None:
        raise ValidationError("Shop not found.")
    summary = await analytics.get_sales_summary(db_path, shop_id, start_date, end_date)
    gst = await analytics.get_gst_collected(db_path, shop_id, start_date, end_date)
    low = await inventory.list_low_stock(db_path, shop_id)
    khata_data = await khata.list_khata_customers_with_balance(db_path, shop_id)
    path = build_analysis_deck(
        shop, summary, gst, low["low_stock"], khata_data,
        [str(i).strip() for i in insights if str(i).strip()], _out_dir(),
    )
    return {
        "file_path": path,
        "start_date": summary["start_date"],
        "end_date": summary["end_date"],
        "revenue": summary["revenue"],
        "bill_count": summary["bill_count"],
    }
