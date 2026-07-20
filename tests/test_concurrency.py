"""§6.6 — two concurrent finalize calls racing the same low-stock item:
exactly one wins, the loser gets a clean OversellError, stock never corrupts.
BEGIN IMMEDIATE serializes writers at the SQLite layer."""

import asyncio

import pytest

from app.agent.errors import OversellError
from app.agent.skills import billing
from app.agent.skills.inventory import receive_stock
from app.db.connection import open_db
from tests.conftest import CHAT_ID, SHOP_ID, seed_product

pytestmark = pytest.mark.asyncio


async def _make_draft(db, chat_id, ref, qty):
    draft = await billing.start_draft_bill(db, SHOP_ID, chat_id, None)
    await billing.add_item_to_draft(db, SHOP_ID, draft["draft_id"], ref, qty)
    await billing.set_payment_mode(db, SHOP_ID, draft["draft_id"], "cash")
    return draft["draft_id"]


async def test_concurrent_finalize_only_one_wins(db):
    maggi = await seed_product(db, "Maggi Noodles 70g", mrp=14, cost=12, gst=12, qty=6)
    # Two drafts (different chats so both stay open), each wanting all 6 units.
    draft_a = await _make_draft(db, CHAT_ID, "Maggi Noodles 70g", 6)
    draft_b = await _make_draft(db, CHAT_ID + 1, "Maggi Noodles 70g", 6)

    results = await asyncio.gather(
        billing.finalize_bill(db, SHOP_ID, draft_a, f"finalize:{draft_a}"),
        billing.finalize_bill(db, SHOP_ID, draft_b, f"finalize:{draft_b}"),
        return_exceptions=True,
    )

    winners = [r for r in results if isinstance(r, dict)]
    losers = [r for r in results if isinstance(r, OversellError)]
    assert len(winners) == 1, f"expected exactly one winner, got {results!r}"
    assert len(losers) == 1
    # the loser saw the POST-decrement stock, reported cleanly
    assert losers[0].payload["shortfalls"][0]["available"] == 0.0

    async with open_db(db) as conn:
        cur = await conn.execute("SELECT qty_on_hand FROM products WHERE id = ?", (maggi,))
        assert float((await cur.fetchone())["qty_on_hand"]) == 0.0   # not negative
        cur = await conn.execute("SELECT COUNT(*) AS n FROM bills")
        assert (await cur.fetchone())["n"] == 1


async def test_concurrent_finalizes_get_distinct_invoice_numbers(db):
    """invoice_no = MAX+1 computed inside BEGIN IMMEDIATE can never collide."""
    await seed_product(db, "Parle-G 250g", mrp=25, cost=20, gst=18, qty=100)
    drafts = []
    for i in range(4):
        drafts.append(await _make_draft(db, CHAT_ID + 10 + i, "Parle-G 250g", 2))

    results = await asyncio.gather(
        *[billing.finalize_bill(db, SHOP_ID, d, f"finalize:{d}") for d in drafts]
    )
    invoice_nos = sorted(r["invoice_no"] for r in results)
    assert invoice_nos == [1, 2, 3, 4]   # sequential, no duplicates, no gaps


async def test_receive_stock_races_finalize_without_corruption(db):
    """A stock receipt and a finalize on the same product serialize; the final
    count is exactly initial + received - sold."""
    maggi = await seed_product(db, "Maggi Noodles 70g", mrp=14, cost=12, gst=12, qty=10)
    draft = await _make_draft(db, CHAT_ID, "Maggi Noodles 70g", 8)

    await asyncio.gather(
        billing.finalize_bill(db, SHOP_ID, draft, f"finalize:{draft}"),
        receive_stock(db, SHOP_ID, "Maggi Noodles 70g", 50),
    )
    async with open_db(db) as conn:
        cur = await conn.execute("SELECT qty_on_hand FROM products WHERE id = ?", (maggi,))
        assert float((await cur.fetchone())["qty_on_hand"]) == 52.0  # 10 + 50 - 8
