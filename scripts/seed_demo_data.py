"""Seed a demo catalog (and optionally a shop) for local testing / the demo.

Usage:
    python -m scripts.seed_demo_data              # seed catalog for the existing shop
    python -m scripts.seed_demo_data --chat 123   # create/find shop for chat id first
"""

from __future__ import annotations

import argparse
import asyncio

from dotenv import load_dotenv

from app.db.connection import db_path_from_env, init_db, open_db
from app.db.demo_catalog import CATALOG, OPENING_STOCK, seed_catalog
from app.db.shops import get_or_create_shop_for_chat


async def run(chat_id: int | None) -> None:
    db = db_path_from_env()
    await init_db(db)
    if chat_id is not None:
        shop = await get_or_create_shop_for_chat(db, chat_id)
    else:
        async with open_db(db) as conn:
            cur = await conn.execute("SELECT * FROM shops LIMIT 1")
            row = await cur.fetchone()
        if row is None:
            raise SystemExit("No shop yet — message the bot once, or pass --chat <id>.")
        shop = dict(row)

    created = await seed_catalog(db, shop["id"])
    print(f"Seeded {created} new (of {len(CATALOG)}) products for shop "
          f"'{shop['name']}' ({shop['id']}).")


if __name__ == "__main__":
    load_dotenv()
    parser = argparse.ArgumentParser()
    parser.add_argument("--chat", type=int, default=None, help="Telegram chat id to bind the shop to")
    args = parser.parse_args()
    asyncio.run(run(args.chat))
