"""Dispatch legacy commands, stable callbacks and the current setup step in order."""

from __future__ import annotations

from ..parsing import UserError, bot_name, parse_password, with_password
from .actions import cancel_setup, control_job, show_status
from .context import DialogueContext, Reply
from .selection import advance_selection
from .setup import accept_link, name_prompt, prepare_recording, resolve_lesson, setup_action
from .texts import HELP_TEXT, WELCOME_TEXT


async def advance(ctx: DialogueContext, text: str, callback: str, message_date: int | None) -> Reply:
    command = text.strip().split(maxsplit=1)[0].split("@")[0] if text.strip().startswith("/") else ""
    link_first = bool(ctx.settings.schedule_groups)
    if callback == "nav:new":
        ctx.session.clear()
        if link_first:
            return ctx.reply("🎬 Надішли запрошення на конференцію або код пари з розкладу.")
        return ctx.reply("🎬 Надішли код пари, наприклад #1234, або всю картку з розкладу.")
    if callback in ("nav:status", "nav:help"):
        command = {"nav:status": "/status", "nav:help": "/help"}[callback]
        callback = ""
    if command == "/start":
        ctx.session.clear()
        return ctx.reply(
            WELCOME_TEXT
            + ("\n\nМожна також спочатку надіслати запрошення на конференцію." if link_first else "")
        )
    if command == "/help":
        return ctx.reply(HELP_TEXT)
    if command == "/cancel":
        return cancel_setup(ctx)
    if command in ("/status", "/stop"):
        return show_status(ctx, command)
    if command == "/retry":
        parts = text.strip().split()
        if len(parts) != 2:
            raise UserError("Використай «Повторити завантаження» під повідомленням про запис.")
        callback = "retry:" + parts[1]
    if callback.startswith(("stop:", "retry:", "recover:")):
        action, job_id = callback.split(":", 1)
        return control_job(ctx, action, job_id)
    if (link_first or "pending_meeting" in ctx.session) and not command:
        reply = await advance_selection(ctx, text, callback, message_date)
        if reply is not None:
            return reply
    if callback:
        parts = callback.split(":")
        if len(parts) != 3 or parts[0] != "s" or parts[1] != ctx.session.get("id"):
            raise UserError(
                "Ця кнопка вже неактуальна. Скористайся останнім повідомленням або надішли код пари."
            )
        if parts[2] == "cancel":
            return cancel_setup(ctx)
        return setup_action(ctx, parts[2])
    if not text.strip():
        raise UserError("Надішли текстове повідомлення.")
    if command:
        raise UserError("Невідома команда. Скористайся /help.")
    if not ctx.session or (
        ctx.session.get("step") not in ("password", "name") and text.strip().startswith("#")
    ):
        return await resolve_lesson(ctx, text, message_date)
    if ctx.session["step"] == "link":
        return accept_link(ctx, text)
    if ctx.session["step"] in ("password", "password_choice"):
        ctx.session["meeting"]["password"] = parse_password(text)
        with_password(ctx.session["meeting"])
        return name_prompt(ctx)
    if ctx.session["step"] == "name":
        return prepare_recording(ctx, bot_name(text))
    raise UserError("Обери кнопку під останнім повідомленням або «Скасувати», щоб почати знову.")
