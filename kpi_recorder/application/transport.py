"""Durable Telegram transport with isolated failures and bounded retries."""

from __future__ import annotations

import asyncio
import json
import logging

from ..bot.updates import identity
from ..conversation import Conversation
from ..integrations.errors import RemoteError
from ..integrations.telegram import Telegram
from ..store import Store

logger = logging.getLogger("kpi_recorder.service")


async def poll_updates(telegram: Telegram, store: Store) -> None:
    while True:
        try:
            store.ingest(await telegram.updates(store.offset()))
        except Exception as exc:
            logger.warning("Telegram polling failed: %s", type(exc).__name__)
            delay = (exc.retry_after or 5) if isinstance(exc, RemoteError) else 5
            await asyncio.sleep(delay)


async def consume_updates(telegram: Telegram, store: Store, conversation: Conversation) -> None:
    while True:
        update = store.next_update()
        if not update:
            await asyncio.sleep(0.3)
            continue
        try:
            query = update.get("callback_query")
            if query:
                try:
                    await telegram.call("answerCallbackQuery", {"callback_query_id": query["id"]})
                except RemoteError:
                    pass
            await conversation.handle(update)
        except Exception as exc:
            logger.error("Telegram update %s failed: %s", update["update_id"], type(exc).__name__)
            with store.atomic():
                failed = store.inbox.failed(update["update_id"], type(exc).__name__)
                chat_id, user_id = identity(update)
                if failed and chat_id == user_id and user_id in conversation.settings.allowed_users:
                    store.emit(
                        f"update:{update['update_id']}:failed",
                        chat_id,
                        "Не вдалося обробити повідомлення. Надішли його повторно або скористайся /start.",
                    )


async def deliver_pending_messages(telegram: Telegram, store: Store) -> None:
    for row in store.pending_messages():
        try:
            await telegram.send({"chat_id": row["chat_id"], **json.loads(row["payload"])})
            store.outbox.delivered(row["id"])
        except RemoteError as exc:
            permanent = 400 <= exc.status < 500 and exc.status not in (408, 429)
            delay = None if permanent or row["attempts"] >= 7 else min(300, 30 * 2 ** row["attempts"])
            if exc.status == 429:
                delay = exc.retry_after if exc.retry_after is not None else 30
                store.outbox.defer_all(delay)
            store.outbox.failed(row["id"], str(exc), retry_after=delay)
            logger.warning("Telegram delivery %s: HTTP %s", row["id"], exc.status)
            if exc.status == 429:
                break
        except Exception as exc:
            store.outbox.failed(row["id"], type(exc).__name__)
            logger.error("Telegram delivery %s failed: %s", row["id"], type(exc).__name__)


async def deliver_messages(telegram: Telegram, store: Store) -> None:
    while True:
        await deliver_pending_messages(telegram, store)
        await asyncio.sleep(1)
