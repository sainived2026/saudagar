"""Durable shop memory (§8): keyed by shop_id, never by conversation/thread.

Survives /new and process restarts because it lives in SQLite, not the model's
context window. The loop hydrates all preferences at session start; the agent
writes here whenever the owner states a standing preference ("always...",
"default ... unless I say...").
"""

from __future__ import annotations

from typing import Any

from app.agent.errors import ValidationError
from app.db.connection import immediate, open_db, utc_now_iso


async def get_shop_preference(db_path: str, shop_id: str, key: str) -> dict[str, Any]:
    async with open_db(db_path) as conn:
        cur = await conn.execute(
            "SELECT value, updated_at FROM shop_memory WHERE shop_id = ? AND key = ?",
            (shop_id, (key or "").strip()),
        )
        row = await cur.fetchone()
    if row is None:
        return {"key": key, "value": None, "found": False}
    return {"key": key, "value": row["value"], "found": True, "updated_at": row["updated_at"]}


async def set_shop_preference(db_path: str, shop_id: str, key: str, value: str) -> dict[str, Any]:
    key = (key or "").strip()
    if not key:
        raise ValidationError("Preference key is required.")
    if value is None or not str(value).strip():
        raise ValidationError("Preference value is required (use delete_shop_preference to clear).")
    async with open_db(db_path) as conn:
        async with immediate(conn):
            await conn.execute(
                """INSERT INTO shop_memory (shop_id, key, value, updated_at)
                   VALUES (?,?,?,?)
                   ON CONFLICT(shop_id, key) DO UPDATE SET value = excluded.value,
                   updated_at = excluded.updated_at""",
                (shop_id, key, str(value).strip(), utc_now_iso()),
            )
    return {"key": key, "value": str(value).strip(), "saved": True}


async def delete_shop_preference(db_path: str, shop_id: str, key: str) -> dict[str, Any]:
    async with open_db(db_path) as conn:
        async with immediate(conn):
            cur = await conn.execute(
                "DELETE FROM shop_memory WHERE shop_id = ? AND key = ?", (shop_id, key)
            )
            deleted = cur.rowcount > 0
    return {"key": key, "deleted": deleted}


async def get_all_preferences(db_path: str, shop_id: str) -> dict[str, str]:
    """Everything stored for the shop — used to hydrate context at session start."""
    async with open_db(db_path) as conn:
        cur = await conn.execute(
            "SELECT key, value FROM shop_memory WHERE shop_id = ? ORDER BY key", (shop_id,)
        )
        rows = await cur.fetchall()
    return {r["key"]: r["value"] for r in rows}
