"""§6.5 — two idempotency layers.

Business level: finalize_bill(draft_id, key) replays the cached result with no
side effects. Transport level: seen_telegram_updates dedups redelivered
update_ids (insert-then-process in one transaction)."""

import pytest

from app.agent.skills import billing
from app.db.connection import open_db
from app.telegram.idempotency import mark_update_seen
from tests.conftest import SHOP_ID, make_draft_with, seed_product

pytestmark = pytest.mark.asyncio


async def test_finalize_twice_same_key_no_double_bill(db):
    maggi = await seed_product(db, "Maggi Noodles 70g", mrp=14, cost=12, gst=12, qty=50)
    draft_id = await make_draft_with(db, [("Maggi Noodles 70g", 6)])
    key = f"finalize:{draft_id}"

    first = await billing.finalize_bill(db, SHOP_ID, draft_id, key)
    second = await billing.finalize_bill(db, SHOP_ID, draft_id, key)

    # same bill returned, flagged as a replay
    assert second["bill_id"] == first["bill_id"]
    assert second["invoice_no"] == first["invoice_no"]
    assert second.get("idempotent_replay") is True

    async with open_db(db) as conn:
        cur = await conn.execute("SELECT COUNT(*) AS n FROM bills")
        assert (await cur.fetchone())["n"] == 1          # no double bill
        cur = await conn.execute("SELECT qty_on_hand FROM products WHERE id = ?", (maggi,))
        assert float((await cur.fetchone())["qty_on_hand"]) == 44.0  # single decrement
        cur = await conn.execute("SELECT COUNT(*) AS n FROM stock_movements")
        assert (await cur.fetchone())["n"] == 1


async def test_replay_works_even_after_draft_is_finalized(db):
    """A crash between commit and reply means the retry sees a finalized draft;
    the cached key must still answer instead of raising DraftNotFound."""
    await seed_product(db, "Maggi Noodles 70g", mrp=14, cost=12, gst=12, qty=50)
    draft_id = await make_draft_with(db, [("Maggi Noodles 70g", 2)])
    key = f"finalize:{draft_id}"
    first = await billing.finalize_bill(db, SHOP_ID, draft_id, key)
    # draft is now status='finalized'; a retry with the same key still succeeds
    replay = await billing.finalize_bill(db, SHOP_ID, draft_id, key)
    assert replay["bill_id"] == first["bill_id"]


async def test_key_and_result_written_atomically_with_bill(db):
    """The idempotency key must commit in the same transaction as the bill."""
    await seed_product(db, "Maggi Noodles 70g", mrp=14, cost=12, gst=12, qty=50)
    draft_id = await make_draft_with(db, [("Maggi Noodles 70g", 1)])
    await billing.finalize_bill(db, SHOP_ID, draft_id, f"finalize:{draft_id}")
    async with open_db(db) as conn:
        cur = await conn.execute("SELECT COUNT(*) AS n FROM idempotency_keys")
        assert (await cur.fetchone())["n"] == 1


async def test_failed_finalize_records_no_key(db):
    """An oversell rollback must not leave a key behind (a later retry after
    restocking should really finalize)."""
    await seed_product(db, "Maggi Noodles 70g", mrp=14, cost=12, gst=12, qty=1)
    draft_id = await make_draft_with(db, [("Maggi Noodles 70g", 5)])
    key = f"finalize:{draft_id}"
    with pytest.raises(Exception):
        await billing.finalize_bill(db, SHOP_ID, draft_id, key)
    async with open_db(db) as conn:
        cur = await conn.execute("SELECT COUNT(*) AS n FROM idempotency_keys")
        assert (await cur.fetchone())["n"] == 0
    # restock and retry with the SAME key → now succeeds for real
    from app.agent.skills.inventory import receive_stock
    await receive_stock(db, SHOP_ID, "Maggi Noodles 70g", 10)
    result = await billing.finalize_bill(db, SHOP_ID, draft_id, key)
    assert result.get("idempotent_replay") is None


async def test_transport_dedup_update_ids(db):
    """A redelivered Telegram update_id is a no-op before any processing."""
    assert await mark_update_seen(db, 1001) is True    # first delivery → process
    assert await mark_update_seen(db, 1001) is False   # redelivery → skip
    assert await mark_update_seen(db, 1002) is True    # different update → process
