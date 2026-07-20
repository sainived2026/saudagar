"""Seed a demo catalog (and optionally a shop) for local testing / the demo.

Usage:
    python -m scripts.seed_demo_data              # seed catalog for the existing shop
    python -m scripts.seed_demo_data --chat 123   # create/find shop for chat id first
"""

from __future__ import annotations

import argparse
import asyncio

from dotenv import load_dotenv

from app.agent.skills.inventory import add_or_update_product, receive_stock
from app.db.connection import db_path_from_env, init_db, open_db
from app.db.shops import get_or_create_shop_for_chat

# name, brand, hsn, unit, is_loose, gst%, cost (ex-GST), mrp (inc-GST), reorder
CATALOG = [
    ("Aashirvaad Atta 5kg", "Aashirvaad", "1101", "packet", False, 5, 230, 270, 5),
    ("Atta (loose)", None, "1101", "kg", True, 0, 30, 36, 20),
    ("Sugar (loose)", None, "1701", "kg", True, 5, 38, 42, 25),
    ("Basmati Rice (loose)", None, "1006", "kg", True, 0, 70, 82, 15),
    ("Toor Dal (loose)", None, "0713", "kg", True, 0, 105, 120, 15),
    ("Fortune Sunflower Oil 1L", "Fortune", "1512", "l", False, 5, 128, 145, 8),
    ("Maggi Noodles 70g", "Nestle", "1902", "packet", False, 12, 12, 14, 24),
    ("Parle-G 250g", "Parle", "1905", "packet", False, 18, 16, 20, 12),
    ("Amul Butter 100g", "Amul", "0405", "piece", False, 12, 50, 62, 6),
    ("Tata Salt 1kg", "Tata", "2501", "packet", False, 0, 24, 28, 10),
    ("Colgate Strong Teeth 100g", "Colgate", "3306", "piece", False, 18, 42, 55, 8),
    ("Surf Excel 1kg", "HUL", "3402", "packet", False, 18, 118, 145, 6),
    ("Dettol Soap 75g", "Dettol", "3401", "piece", False, 18, 30, 40, 12),
]

OPENING_STOCK = {
    "Aashirvaad Atta 5kg": 12, "Atta (loose)": 80, "Sugar (loose)": 60,
    "Basmati Rice (loose)": 40, "Toor Dal (loose)": 30, "Fortune Sunflower Oil 1L": 12,
    "Maggi Noodles 70g": 48, "Parle-G 250g": 30,
    "Amul Butter 100g": 10, "Tata Salt 1kg": 20, "Colgate Strong Teeth 100g": 15,
    "Surf Excel 1kg": 8, "Dettol Soap 75g": 25,
}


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

    for name, brand, hsn, unit, loose, gst, cost, mrp, reorder in CATALOG:
        result = await add_or_update_product(
            db, shop["id"], name, hsn, unit, loose, gst, cost, mrp, reorder, brand
        )
        if result["created"] and OPENING_STOCK.get(name):
            await receive_stock(db, shop["id"], result["product"]["id"], OPENING_STOCK[name])
        print(("created" if result["created"] else "updated"), name)
    print(f"Seeded {len(CATALOG)} products for shop '{shop['name']}' ({shop['id']}).")


if __name__ == "__main__":
    load_dotenv()
    parser = argparse.ArgumentParser()
    parser.add_argument("--chat", type=int, default=None, help="Telegram chat id to bind the shop to")
    args = parser.parse_args()
    asyncio.run(run(args.chat))
