"""Transactional Telegram update boundary; dialogue rules live under bot."""

from __future__ import annotations

import copy

from .bot.actions import STATE_LABELS
from .bot.context import DialogueContext
from .bot.router import advance
from .clients import Schedule
from .config import Settings
from .parsing import UserError
from .presentation import navigation
from .store import LESSON_ALREADY_RECORDING, Store

__all__ = ["Conversation", "STATE_LABELS"]


class Conversation:
    """Authenticate updates and commit session, jobs and reply in one SQLite transaction."""

    def __init__(self, settings: Settings, store: Store, schedule: Schedule):
        self.settings, self.store, self.schedule = settings, store, schedule

    async def handle(self, update: dict):
        query = update.get("callback_query", {})
        message = query.get("message") if query else update.get("message")
        if not message or message.get("chat", {}).get("type") != "private":
            self.store.update_done(update["update_id"])
            return
        user_id = (query.get("from") or message.get("from") or {}).get("id")
        chat_id = message["chat"]["id"]
        if user_id not in self.settings.allowed_users:
            with self.store.atomic():
                self.store.emit(
                    f"update:{update['update_id']}", chat_id, "Доступ до бота надає адміністратор."
                )
                self.store.update_done(update["update_id"])
            return
        original = self.store.session(chat_id)
        try:
            session, text, buttons, jobs = await self.advance(
                copy.deepcopy(original),
                user_id,
                chat_id,
                message.get("text", ""),
                query.get("data", ""),
                message_date=(message.get("forward_origin") or {}).get("date") or message.get("date"),
            )
        except UserError as exc:
            session, text, buttons, jobs = original, f"💬 {exc}", None, []
        with self.store.atomic():
            # A draft can be prepared while another user is claiming the same occurrence.
            if any(
                job["state"] == "queued"
                and not self.store.job(job["id"])
                and self.store.lesson_busy_by_other(job["lesson"], user_id)
                for job in jobs
            ):
                session, text, buttons, jobs = original, LESSON_ALREADY_RECORDING, None, []
            if group := session.pop("remember_group", None):
                self.store.save_preferred_group(user_id, group)
            self.store.save_session(chat_id, session)
            for job in jobs:
                self.store.put_job(job)
            self.store.emit(
                f"update:{update['update_id']}",
                chat_id,
                text,
                (buttons or []) + navigation(session),
            )
            self.store.update_done(update["update_id"])

    async def advance(
        self,
        s: dict,
        user_id: int,
        chat_id: int,
        text: str,
        callback: str,
        *,
        message_date: int | None = None,
    ):
        context = DialogueContext(self.settings, self.store, self.schedule, s, user_id, chat_id)
        return await advance(context, text, callback, message_date)
