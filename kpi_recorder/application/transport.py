"""Durable Telegram transport with isolated failures and bounded retries."""

from __future__ import annotations

import asyncio
import json
import logging

from ..bot.updates import identity
from ..config import Settings
from ..conversation import Conversation
from ..integrations.errors import RemoteError
from ..integrations.telegram import Telegram
from ..store import Store
from .forum import approved_targets, attachment_for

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


def fail_forum_delivery(store: Store, row, job: dict | None, outcome: str):
    with store.atomic():
        store.outbox.failed(row["id"], outcome)
        if job:
            store.emit(
                f"job:{job['id']}:forum_delivery_issue",
                job["user_id"],
                "Не вдалося підтвердити всі публікації в Telegram. Запис доступний у матеріалах пари.",
            )


async def deliver_pending_messages(
    telegram: Telegram, store: Store, settings: Settings | None = None
) -> None:
    for row in store.pending_messages():
        forum = bool(row["forum_job"] or row["thread_id"])
        if not forum and row["chat_id"] < 0:
            # Old group rows have no persisted approval or route to validate.
            store.outbox.failed(row["id"], "legacy group delivery has no forum approval")
            continue
        job = store.job(row["forum_job"]) if forum else None
        if not settings or (job and job["user_id"] not in settings.allowed_users):
            job = None
        attachment = None
        if forum:
            if row["dispatch_started"]:
                fail_forum_delivery(store, row, job, "unconfirmed forum delivery")
                continue
            if settings is None or not job or job["state"] != "complete":
                fail_forum_delivery(store, row, job, "forum delivery disabled or job unavailable")
                continue
            targets, limit = approved_targets(settings, job)
            if (row["chat_id"], row["thread_id"]) not in targets:
                fail_forum_delivery(store, row, job, "forum destination no longer authorized")
                continue
            attachment = attachment_for(settings, row["attachment"], limit)
        try:
            payload = {**json.loads(row["payload"]), "chat_id": row["chat_id"]}
            if forum:
                # Persist before leaving SQLite. The Bot API has no idempotency key for a post.
                payload.update(message_thread_id=row["thread_id"], protect_content=True)
                store.outbox.start_dispatch(row["id"])
            if attachment:
                await telegram.send_video(payload, attachment)
            else:
                await telegram.send(payload)
            store.outbox.delivered(row["id"])
        except RemoteError as exc:
            if forum and exc.status != 429:
                fail_forum_delivery(store, row, job, str(exc))
            else:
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
            if forum:
                fail_forum_delivery(store, row, job, type(exc).__name__)
            else:
                store.outbox.failed(row["id"], type(exc).__name__)
            logger.error("Telegram delivery %s failed: %s", row["id"], type(exc).__name__)


async def deliver_messages(telegram: Telegram, store: Store, settings: Settings) -> None:
    while True:
        await deliver_pending_messages(telegram, store, settings)
        await asyncio.sleep(1)
