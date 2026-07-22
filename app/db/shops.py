"""Shop registry: telegram_chat_id -> shop mapping (§7)."""

from __future__ import annotations

import os
from typing import Any

from app.db.connection import immediate, new_id, open_db


async def get_shop(db_path: str, shop_id: str) -> dict[str, Any] | None:
    async with open_db(db_path) as conn:
        cur = await conn.execute("SELECT * FROM shops WHERE id = ?", (shop_id,))
        row = await cur.fetchone()
    return dict(row) if row else None


async def get_or_create_shop_for_chat(db_path: str, chat_id: int) -> dict[str, Any]:
    """Map a Telegram chat to its shop, creating one on first contact.

    A newly created shop gets the demo starter catalog so a reviewer's first
    message lands in a working store (unless SAUDAGAR_SKIP_SEED is set)."""
    created = False
    async with open_db(db_path) as conn:
        cur = await conn.execute(
            "SELECT * FROM shops WHERE telegram_chat_id = ?", (chat_id,)
        )
        row = await cur.fetchone()
        if row is None:
            async with immediate(conn):
                # Re-check inside the write lock (two updates racing on first contact).
                cur = await conn.execute(
                    "SELECT * FROM shops WHERE telegram_chat_id = ?", (chat_id,)
                )
                row = await cur.fetchone()
                if row is None:
                    created = True
                    shop_id = new_id()
                    await conn.execute(
                        "INSERT INTO shops (id, name, gstin, address, telegram_chat_id) "
                        "VALUES (?,?,?,?,?)",
                        (
                            shop_id,
                            os.environ.get("SAUDAGAR_SHOP_NAME", "Saudagar Kirana Store"),
                            os.environ.get("SAUDAGAR_SHOP_GSTIN", "22AAAAA0000A1Z5"),
                            os.environ.get("SAUDAGAR_SHOP_ADDRESS",
                                           "12 Bazaar Road, Raipur, Chhattisgarh"),
                            chat_id,
                        ),
                    )
                    cur = await conn.execute("SELECT * FROM shops WHERE id = ?", (shop_id,))
                    row = await cur.fetchone()
        shop = dict(row)
    if created and not os.environ.get("SAUDAGAR_SKIP_SEED"):
        from app.db.demo_catalog import seed_catalog

        await seed_catalog(db_path, shop["id"])
    return shop
