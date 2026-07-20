"""Transport-level idempotency (§6.5/§7.5): dedup Telegram update_ids.

Insert-then-process, one transaction: INSERT OR IGNORE takes the write lock,
so exactly one delivery of a given update_id wins; redeliveries see rowcount 0
and are dropped before any agent/tool work happens.
"""

from __future__ import annotations

from app.db.connection import immediate, open_db, utc_now_iso


async def mark_update_seen(db_path: str, update_id: int) -> bool:
    """True if this update is new (caller should process it); False if it was
    already handled (redelivery — skip)."""
    async with open_db(db_path) as conn:
        async with immediate(conn):
            cur = await conn.execute(
                "INSERT OR IGNORE INTO seen_telegram_updates (update_id, processed_at) VALUES (?,?)",
                (update_id, utc_now_iso()),
            )
            return cur.rowcount > 0
