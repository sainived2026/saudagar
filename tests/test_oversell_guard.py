"""§6.2 — the oversell guard: finalize re-reads stock inside BEGIN IMMEDIATE,
rolls the WHOLE bill back, and reports EVERY short line at once."""

import pytest

from app.agent.errors import BelowCostError, EmptyDraftError, OversellError
from app.agent.skills import billing
from app.db.connection import open_db
from tests.conftest import CHAT_ID, SHOP_ID, make_draft_with, seed_product

pytestmark = pytest.mark.asyncio


async def stock_of(db, product_id):
    async with open_db(db) as conn:
        cur = await conn.execute("SELECT qty_on_hand FROM products WHERE id = ?", (product_id,))
        return float((await cur.fetchone())["qty_on_hand"])


async def test_oversell_refused_with_correct_shortfall(db):
    maggi = await seed_product(db, "Maggi Noodles 70g", mrp=14, cost=12, gst=12, qty=6)
    draft_id = await make_draft_with(db, [("Maggi Noodles 70g", 10)])

    with pytest.raises(OversellError) as exc:
        await billing.finalize_bill(db, SHOP_ID, draft_id, f"finalize:{draft_id}")

    shortfalls = exc.value.payload["shortfalls"]
    assert shortfalls == [{
        "product_name": "Maggi Noodles 70g", "requested": 10.0,
        "available": 6.0, "short_by": 4.0,
    }]
    # whole bill rolled back: stock untouched, draft still open, no bill row
    assert await stock_of(db, maggi) == 6.0
    async with open_db(db) as conn:
        cur = await conn.execute("SELECT status FROM draft_bills WHERE id = ?", (draft_id,))
        assert (await cur.fetchone())["status"] == "open"
        cur = await conn.execute("SELECT COUNT(*) AS n FROM bills")
        assert (await cur.fetchone())["n"] == 0


async def test_all_short_lines_reported_at_once(db):
    await seed_product(db, "Maggi Noodles 70g", mrp=14, cost=12, gst=12, qty=2)
    await seed_product(db, "Amul Butter 100g", mrp=62, cost=50, gst=12, qty=1)
    await seed_product(db, "Parle-G 250g", mrp=25, cost=20, gst=18, qty=50)
    draft_id = await make_draft_with(
        db, [("Maggi Noodles 70g", 5), ("Amul Butter 100g", 3), ("Parle-G 250g", 2)]
    )
    with pytest.raises(OversellError) as exc:
        await billing.finalize_bill(db, SHOP_ID, draft_id, f"finalize:{draft_id}")
    names = {s["product_name"] for s in exc.value.payload["shortfalls"]}
    # BOTH short items listed (not just the first); the in-stock one is not
    assert names == {"Maggi Noodles 70g", "Amul Butter 100g"}


async def test_exact_stock_is_not_an_oversell(db):
    maggi = await seed_product(db, "Maggi Noodles 70g", mrp=14, cost=12, gst=12, qty=6)
    draft_id = await make_draft_with(db, [("Maggi Noodles 70g", 6)])
    result = await billing.finalize_bill(db, SHOP_ID, draft_id, f"finalize:{draft_id}")
    assert result["invoice_no"] == 1
    assert await stock_of(db, maggi) == 0.0


async def test_finalize_decrements_stock_and_logs_movement(db):
    maggi = await seed_product(db, "Maggi Noodles 70g", mrp=14, cost=12, gst=12, qty=50)
    draft_id = await make_draft_with(db, [("Maggi Noodles 70g", 6)])
    result = await billing.finalize_bill(db, SHOP_ID, draft_id, f"finalize:{draft_id}")
    assert await stock_of(db, maggi) == 44.0
    async with open_db(db) as conn:
        cur = await conn.execute(
            "SELECT delta, reason, ref_id FROM stock_movements WHERE product_id = ?", (maggi,)
        )
        rows = await cur.fetchall()
    assert [(float(r["delta"]), r["reason"], r["ref_id"]) for r in rows] == [
        (-6.0, "bill_finalize", result["bill_id"])
    ]


async def test_abandoned_draft_costs_nothing(db):
    """§6.4 — drafts never touch stock until finalize commits."""
    maggi = await seed_product(db, "Maggi Noodles 70g", mrp=14, cost=12, gst=12, qty=50)
    draft_id = await make_draft_with(db, [("Maggi Noodles 70g", 10)])
    assert await stock_of(db, maggi) == 50.0
    await billing.cancel_draft_bill(db, SHOP_ID, draft_id)
    assert await stock_of(db, maggi) == 50.0
    async with open_db(db) as conn:
        cur = await conn.execute("SELECT COUNT(*) AS n FROM stock_movements")
        assert (await cur.fetchone())["n"] == 0


async def test_empty_draft_refused(db):
    draft = await billing.start_draft_bill(db, SHOP_ID, CHAT_ID)
    await billing.set_payment_mode(db, SHOP_ID, draft["draft_id"], "cash")
    with pytest.raises(EmptyDraftError):
        await billing.finalize_bill(db, SHOP_ID, draft["draft_id"], "finalize:empty")


async def test_below_cost_sale_refused(db):
    """§6.7 — compare EX-GST unit price against ex-GST cost, not the MRP."""
    # mrp 14 @18% → ex-GST 11.86 < cost 12 → refuse
    await seed_product(db, "Loss Leader 70g", mrp=14, cost=12.5, gst=18, qty=50)
    with pytest.raises(BelowCostError):
        await make_draft_with(db, [("Loss Leader 70g", 1)])


async def test_normal_margin_not_falsely_flagged_below_cost(db):
    """The apples-to-oranges bug: GST-inclusive MRP 14 vs cost 12 must NOT
    trigger when the ex-GST price (11.86...) is checked against cost 11."""
    await seed_product(db, "Healthy Margin 70g", mrp=14, cost=11, gst=18, qty=50)
    draft_id = await make_draft_with(db, [("Healthy Margin 70g", 2)])
    result = await billing.finalize_bill(db, SHOP_ID, draft_id, f"finalize:{draft_id}")
    assert result["grand_total"] == 28.0
