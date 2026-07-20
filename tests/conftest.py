"""Shared fixtures: a fresh temp SQLite DB (real file — WAL needs one) with a
seeded shop and a few products."""

from __future__ import annotations

import pytest_asyncio

from app.db.connection import immediate, init_db, new_id, open_db

SHOP_ID = "shop-test"
CHAT_ID = 4242


@pytest_asyncio.fixture
async def db(tmp_path):
    """Path to an initialized DB containing one shop."""
    path = str(tmp_path / "test.db")
    await init_db(path)
    async with open_db(path) as conn:
        async with immediate(conn):
            await conn.execute(
                "INSERT INTO shops (id, name, gstin, address, telegram_chat_id) VALUES (?,?,?,?,?)",
                (SHOP_ID, "Test Kirana", "22AAAAA0000A1Z5", "Test Road", CHAT_ID),
            )
    return path


async def seed_product(
    db_path: str,
    name: str,
    *,
    mrp: float,
    cost: float,
    gst: float,
    qty: float = 0,
    unit: str = "packet",
    hsn: str = "2104",
    is_loose: bool = False,
    reorder: float = 0,
    brand: str | None = None,
) -> str:
    """Insert a product directly (bypasses tool-level guards, for test setup)."""
    product_id = new_id()
    async with open_db(db_path) as conn:
        async with immediate(conn):
            await conn.execute(
                """INSERT INTO products (id, shop_id, name, brand, hsn_code, unit, is_loose,
                   gst_rate, cost_price, mrp, qty_on_hand, reorder_level)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                (product_id, SHOP_ID, name, brand, hsn, unit, int(is_loose),
                 str(gst), str(cost), str(mrp), str(qty), str(reorder)),
            )
    return product_id


async def make_draft_with(db_path: str, items: list[tuple[str, float]],
                          customer: str | None = None, mode: str | None = "cash") -> str:
    """Create an open draft with the given (product_ref, qty) lines."""
    from app.agent.skills import billing

    draft = await billing.start_draft_bill(db_path, SHOP_ID, CHAT_ID, customer)
    draft_id = draft["draft_id"]
    for ref, qty in items:
        await billing.add_item_to_draft(db_path, SHOP_ID, draft_id, ref, qty)
    if mode:
        await billing.set_payment_mode(db_path, SHOP_ID, draft_id, mode)
    return draft_id
