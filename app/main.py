"""Saudagar entrypoint: wires Telegram long polling to the agent loop.

Run with:  python -m app.main
"""

from __future__ import annotations

import logging
import os
import sys

from dotenv import load_dotenv
from telegram.ext import Application, CommandHandler, MessageHandler, filters

from app.db.connection import db_path_from_env, init_db
from app.telegram import handlers


def main() -> None:
    load_dotenv()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)

    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        sys.exit("TELEGRAM_BOT_TOKEN is not set — put it in .env (see .env.example).")
    if not (os.environ.get("ANTHROPIC_API_KEY") or "").strip():
        sys.exit("ANTHROPIC_API_KEY is not set — the agent loop needs it (see .env.example).")

    async def post_init(app: Application) -> None:
        await init_db(db_path_from_env())
        logging.getLogger("saudagar").info(
            "DB ready at %s — polling as @%s", db_path_from_env(), app.bot.username
        )

    app = (
        Application.builder()
        .token(token)
        .post_init(post_init)
        .concurrent_updates(True)  # chats run in parallel; per-chat lock serializes
        .build()
    )
    app.add_handler(CommandHandler("start", handlers.cmd_start))
    app.add_handler(CommandHandler("new", handlers.cmd_new))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handlers.on_text))

    # Long polling everywhere — dev and prod alike (§1/§7).
    app.run_polling(allowed_updates=["message"])


if __name__ == "__main__":
    main()
