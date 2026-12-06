"""Private link-first setup using configured schedule groups."""

from __future__ import annotations

import uuid

from ..parsing import URL_RE, UserError, invitation, lesson_code
from ..store import LESSON_ALREADY_RECORDING
from .context import DialogueContext, Reply
from .setup import accept_meeting, lookup_lesson

SELECTION_STEPS = {"select_group", "select_lesson", "enter_code"}


async def show_lessons(ctx: DialogueContext) -> Reply:
    group = ctx.session["selected_group"]
    label = ctx.settings.schedule_groups.get(group)
    if label is None:
        return choose_group(ctx)
    try:
        choices = await ctx.schedule.today_lessons(group)
    except UserError as exc:
        text, choices = str(exc), []
    else:
        text = f"{label} · Обери пару на сьогодні." if choices else f"{label} · Сьогодні пар немає."
    # Keep within Telegram's keyboard limit. Any occurrence can still be entered by code.
    choices = choices[:90]
    ctx.session.update(id=uuid.uuid4().hex, step="select_lesson", choices=choices)
    return ctx.reply(
        text,
        ctx.controls(
            [(entry["label"], f"pair{index}") for index, entry in enumerate(choices)]
            + [("Ввести код", "enter_code"), ("Змінити групу", "choose_group")]
        ),
    )


def choose_group(ctx: DialogueContext) -> Reply:
    ctx.session.update(id=uuid.uuid4().hex, step="select_group", choices=[])
    return ctx.reply(
        "Введи назву своєї групи або код пари з розкладу.",
        ctx.controls([("Ввести код", "enter_code")]),
    )


async def advance_selection(
    ctx: DialogueContext, text: str, callback: str, message_date: int | None
) -> Reply | None:
    step = ctx.session.get("step")
    if not ctx.session and not callback and URL_RE.search(text):
        # A copied schedule card can contain a URL as well as a lesson code.
        try:
            lesson_code(text)
        except UserError:
            meeting = invitation(text, ctx.settings.bbb_hosts)
        else:
            return None
        ctx.session = {"pending_meeting": meeting}
        group = ctx.store.preferred_group(ctx.user_id)
        if group in ctx.settings.schedule_groups:
            ctx.session["selected_group"] = group
            return await show_lessons(ctx)
        return choose_group(ctx)
    if step not in SELECTION_STEPS:
        return None
    if callback:
        prefix = f"s:{ctx.session['id']}:"
        if not callback.startswith(prefix):
            return None
        action = callback.removeprefix(prefix)
        if action == "choose_group":
            return choose_group(ctx)
        if action == "enter_code":
            ctx.session.update(id=uuid.uuid4().hex, step="enter_code", choices=[])
            return ctx.reply("Введи код пари з розкладу.")
        if (
            step != "select_lesson"
            or not action.startswith("pair")
            or len(action) not in (5, 6)
            or not action[4:].isdecimal()
        ):
            return None
        index = int(action[4:])
        if index >= len(ctx.session["choices"]):
            raise UserError("Обери пару з останнього повідомлення.")
        selected = ctx.session["choices"][index]
        lesson = await ctx.schedule.resolve(selected["code"], week_start=selected["week_start"])
        if (
            ctx.session["selected_group"] not in ctx.settings.schedule_groups
            or lesson["occurrence_id"] != selected["occurrence_id"]
            or lesson["recorded_at"] != selected["date"]
            or not any(
                str(group["id"]) == ctx.session["selected_group"] for group in lesson.get("groups", [])
            )
        ):
            raise UserError("Розклад змінився. Обери групу ще раз або введи актуальний код пари.")
    else:
        if step != "enter_code":
            for group, label in ctx.settings.schedule_groups.items():
                if text.strip().casefold() in (label.casefold(), group.casefold()):
                    ctx.session.update(selected_group=group, remember_group=group)
                    return await show_lessons(ctx)
        lesson = await lookup_lesson(ctx, lesson_code(text), message_date)
    if ctx.store.lesson_busy_by_other(lesson, ctx.user_id):
        raise UserError(LESSON_ALREADY_RECORDING)
    ctx.session["lesson"] = lesson
    meeting = ctx.session.pop("pending_meeting")
    for key in ("choices", "selected_group"):
        ctx.session.pop(key, None)
    return accept_meeting(ctx, meeting)
