"""Telegram wiring (§7): long polling, update dedup, chunked replies,
documents as documents."""

from __future__ import annotations

import asyncio
import logging
import os
import re
import time
from pathlib import Path

from telegram import Update
from telegram.constants import ChatAction
from telegram.ext import ContextTypes

from app.agent.loop import AgentSession
from app.db.connection import db_path_from_env
from app.db.shops import get_or_create_shop_for_chat
from app.telegram.idempotency import mark_update_seen

log = logging.getLogger("saudagar.telegram")

TELEGRAM_LIMIT = 4096
CHUNK_AT = 3900  # headroom under the hard limit

_sessions: dict[int, AgentSession] = {}
_session_seen: dict[int, float] = {}  # chat_id -> last-activity monotonic time
_sessions_lock = asyncio.Lock()

# Evict idle sessions so long-lived deployments don't accumulate agent
# subprocesses/RAM. Each session holds a Claude CLI subprocess, so the cap and
# idle window matter more for handles than for memory.
SESSION_IDLE_TIMEOUT = float(os.environ.get("SAUDAGAR_SESSION_IDLE_S", "3600"))
SESSION_MAX = int(os.environ.get("SAUDAGAR_SESSION_MAX", "200"))


def _owner_lock_ok(chat_id: int) -> bool:
    owner = os.environ.get("SAUDAGAR_OWNER_CHAT_ID", "").strip()
    return not owner or str(chat_id) == owner


async def _evict_stale_locked(now: float) -> None:
    """Called while holding _sessions_lock. Drop idle sessions, and if still
    over the cap, the least-recently-used ones."""
    stale = [cid for cid, seen in _session_seen.items()
             if now - seen > SESSION_IDLE_TIMEOUT and cid in _sessions]
    if len(_sessions) - len(stale) > SESSION_MAX:
        alive = sorted((c for c in _sessions if c not in stale),
                       key=lambda c: _session_seen.get(c, 0))
        stale += alive[: len(_sessions) - len(stale) - SESSION_MAX]
    for cid in stale:
        session = _sessions.pop(cid, None)
        _session_seen.pop(cid, None)
        if session is not None:
            try:
                await session.close()
            except Exception:
                log.warning("closing idle session %s failed", cid, exc_info=True)


async def _get_session(chat_id: int) -> AgentSession:
    async with _sessions_lock:
        now = time.monotonic()
        await _evict_stale_locked(now)
        session = _sessions.get(chat_id)
        if session is None:
            db_path = db_path_from_env()
            shop = await get_or_create_shop_for_chat(db_path, chat_id)
            session = AgentSession(db_path, shop, chat_id)
            _sessions[chat_id] = session
        _session_seen[chat_id] = now
        return session


def to_plain_text(text: str) -> str:
    """Strip Markdown so replies read cleanly in Telegram (sent as plain text).

    Belt-and-suspenders with the system prompt: even if the model emits **bold**,
    headings, backticks, tables, or links, the owner never sees raw * / # / `
    clutter. Bullet markers are normalised to a tidy dot."""
    # code fences / inline backticks
    text = re.sub(r"```[a-zA-Z]*\n?", "", text)
    text = text.replace("`", "")
    # headings:  ## Foo  ->  Foo
    text = re.sub(r"(?m)^\s{0,3}#{1,6}\s*", "", text)
    # bold / italic
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text, flags=re.S)
    text = re.sub(r"__(.+?)__", r"\1", text, flags=re.S)
    text = re.sub(r"(?<!\w)\*(.+?)\*(?!\w)", r"\1", text, flags=re.S)
    text = re.sub(r"(?<!\w)_(.+?)_(?!\w)", r"\1", text, flags=re.S)
    text = text.replace("**", "").replace("__", "")
    # links [label](url) -> label (url)
    text = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r"\1 (\2)", text)
    # markdown table separator rows like |---|:--:|
    text = re.sub(r"(?m)^\s*\|?[\s:|+-]*\|[\s:|+-]*\|?\s*$", "", text)
    # trim outer pipes on remaining table rows:  | a | b | -> a | b
    text = re.sub(r"(?m)^\s*\|\s?(.*?)\s?\|\s*$", r"\1", text)
    # tidy bullet markers
    text = re.sub(r"(?m)^(\s*)[-*]\s+", r"\1• ", text)
    # collapse 3+ blank lines
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def chunk_text(text: str, limit: int = CHUNK_AT) -> list[str]:
    """Split long replies at line boundaries so we never hit Telegram's cap."""
    if len(text) <= limit:
        return [text]
    chunks, current = [], ""
    for line in text.split("\n"):
        while len(line) > limit:  # single monster line
            chunks.append(line[:limit])
            line = line[limit:]
        if len(current) + len(line) + 1 > limit:
            chunks.append(current)
            current = line
        else:
            current = f"{current}\n{line}" if current else line
    if current:
        chunks.append(current)
    return chunks


async def _keep_typing(bot, chat_id: int, stop: asyncio.Event) -> None:
    """Telegram's typing indicator lasts ~5s; refresh it while the agent works."""
    try:
        while not stop.is_set():
            await bot.send_chat_action(chat_id=chat_id, action=ChatAction.TYPING)
            try:
                await asyncio.wait_for(stop.wait(), timeout=4.5)
            except asyncio.TimeoutError:
                pass
    except Exception:
        pass  # cosmetic only


async def _send_reply(update: Update, reply: str, documents: list[str]) -> None:
    for chunk in chunk_text(to_plain_text(reply)):
        await update.effective_chat.send_message(chunk)
    for doc_path in documents:
        path = Path(doc_path)
        if not path.exists():
            log.error("generated document missing on disk: %s", doc_path)
            continue
        with path.open("rb") as fh:
            await update.effective_chat.send_document(fh, filename=path.name)


async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.message is None or not update.message.text:
        return
    chat_id = update.effective_chat.id
    if not _owner_lock_ok(chat_id):
        await update.effective_chat.send_message(
            "This bot is locked to its shop owner's chat."
        )
        return
    # Transport-level idempotency BEFORE doing anything (§6.5).
    if not await mark_update_seen(db_path_from_env(), update.update_id):
        log.info("duplicate update %s dropped", update.update_id)
        return

    session = await _get_session(chat_id)
    stop_typing = asyncio.Event()
    typing_task = asyncio.create_task(_keep_typing(context.bot, chat_id, stop_typing))
    try:
        reply, documents = await session.handle_message(update.message.text)
        await _send_reply(update, reply, documents)
    except Exception:
        log.exception("agent turn failed for chat %s", chat_id)
        await update.effective_chat.send_message(
            "Kuch gadbad ho gayi — something broke on my side. Your books are safe "
            "(nothing half-finishes). Please try that again."
        )
    finally:
        stop_typing.set()
        await typing_task


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat_id = update.effective_chat.id
    if not _owner_lock_ok(chat_id):
        return
    if not await mark_update_seen(db_path_from_env(), update.update_id):
        return
    session = await _get_session(chat_id)
    await update.effective_chat.send_message(
        f"Namaste! Saudagar here — running the books for {session.shop['name']}.\n\n"
        "Talk to me normally:\n"
        "• \"50 packets of Maggi came in, cost ₹12, MRP ₹14\"\n"
        "• \"Bill 2 atta and a butter for Ramesh, on khata\"\n"
        "• \"How much sugar is left?\" · \"Send me that bill as a PDF\"\n"
        "• \"Make this week's analysis deck\"\n\n"
        "/new starts a fresh conversation (your stock, khata and preferences "
        "are permanent — they survive it)."
    )


async def cmd_new(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat_id = update.effective_chat.id
    if not _owner_lock_ok(chat_id):
        return
    if not await mark_update_seen(db_path_from_env(), update.update_id):
        return
    session = await _get_session(chat_id)
    await session.reset()
    await update.effective_chat.send_message(
        "Fresh chat. (Stock, bills, khata and your standing preferences are all "
        "still exactly where you left them.)"
    )
