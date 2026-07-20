"""SQLite connection helpers: WAL mode, BEGIN IMMEDIATE transactions.

Every tool opens its own connection and runs its mutation inside a single
`immediate()` transaction. BEGIN IMMEDIATE takes SQLite's reserved write lock
up front, so concurrent finalize/receive calls serialize at the DB layer
(build prompt §6.2/§6.6) instead of racing between read and write.
"""

from __future__ import annotations

import os
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path

import aiosqlite

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
DEFAULT_DB_PATH = str(_REPO_ROOT / "var" / "saudagar.db")
_SCHEMA_PATH = Path(__file__).resolve().parent / "schema.sql"


def db_path_from_env() -> str:
    return os.environ.get("SAUDAGAR_DB") or DEFAULT_DB_PATH


def new_id() -> str:
    return uuid.uuid4().hex


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@asynccontextmanager
async def open_db(db_path: str | None = None):
    """Open a connection in autocommit mode (transactions are explicit)."""
    path = db_path or db_path_from_env()
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = await aiosqlite.connect(path, isolation_level=None)
    try:
        conn.row_factory = aiosqlite.Row
        await conn.execute("PRAGMA journal_mode=WAL")
        await conn.execute("PRAGMA foreign_keys=ON")
        # Wait up to 30s for a competing writer instead of failing fast.
        await conn.execute("PRAGMA busy_timeout=30000")
        yield conn
    finally:
        await conn.close()


@asynccontextmanager
async def immediate(conn: aiosqlite.Connection):
    """One write transaction holding the reserved lock from the first statement."""
    await conn.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        await conn.execute("ROLLBACK")
        raise
    else:
        await conn.execute("COMMIT")


async def init_db(db_path: str | None = None) -> None:
    """Create all tables if missing (idempotent — schema uses IF NOT EXISTS)."""
    schema = _SCHEMA_PATH.read_text(encoding="utf-8")
    async with open_db(db_path) as conn:
        await conn.executescript(schema)
