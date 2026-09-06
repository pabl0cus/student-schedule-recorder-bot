"""Publish the short command menu without sending chat messages."""

import asyncio

import httpx

from kpi_recorder.clients import Telegram
from kpi_recorder.config import Settings
from kpi_recorder.presentation import BOT_COMMANDS


async def main():
    settings = Settings.from_env()
    if not settings.telegram_token:
        raise SystemExit("TELEGRAM_BOT_TOKEN is required")
    async with httpx.AsyncClient() as client:
        telegram = Telegram(settings.telegram_token, client)
        scopes = [{"type": "default"}, {"type": "all_private_chats"}]
        scopes.extend({"type": "chat", "chat_id": user_id} for user_id in settings.allowed_users)
        for scope in scopes:
            for language in ("", "uk", "ru", "en"):
                target = {"scope": scope, "language_code": language}
                existing = await telegram.call("getMyCommands", target)
                # Default applies to all languages. Replace any older explicit overrides as well.
                if not language or existing:
                    await telegram.call("setMyCommands", {**target, "commands": BOT_COMMANDS})
                    assert await telegram.call("getMyCommands", target) == BOT_COMMANDS
    print("Telegram menu verified: /start, /help. No chat messages sent.")


if __name__ == "__main__":
    asyncio.run(main())
