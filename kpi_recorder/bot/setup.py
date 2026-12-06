"""Lesson selection, invitation/password parsing and explicit recording start."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from ..config import DEFAULT_NAME
from ..forum import forum_plan
from ..parsing import PLATFORMS, UserError, invitation, lesson_code, with_password
from ..store import ACTIVE_STATES, LESSON_ALREADY_RECORDING
from .context import DialogueContext, Reply
from .keyboards import button


def name_prompt(ctx: DialogueContext) -> Reply:
    ctx.session["step"] = "name_choice"
    return ctx.reply(
        f"👤 Задай ім’я для бота в конференції або залиш стандартне:\n\n«{DEFAULT_NAME}».",
        ctx.controls([("✓ Продовжити зі стандартним", "default"), ("✏️ Змінити ім’я", "rename")]),
    )


def prepare_recording(ctx: DialogueContext, name: str) -> Reply:
    plan = forum_plan(ctx.settings, ctx.session["lesson"])
    if not plan or ctx.store.hide_next_recording(ctx.user_id):
        return start_recording(ctx, name)
    ctx.session.update(id=uuid.uuid4().hex, step="delivery_choice", recording_name=name, forum_plan=plan)
    content = "відео або посилання" if plan["video_max_bytes"] else "посилання"
    labels = "\n".join(f"• {target[2]}" for target in plan["targets"])
    return ctx.reply(
        f"Додатково опублікувати {content} у цих топіках Telegram?\n{labels}\n\n"
        "Підтвердь публікацію лише якщо маєш дозвіл на поширення запису.",
        ctx.controls([("Почати і опублікувати в топіках", "publish"), ("Почати, лише сайт", "site_only")]),
    )


def start_recording(ctx: DialogueContext, name: str, *, plan: dict | None = None) -> Reply:
    if ctx.store.lesson_busy_by_other(ctx.session["lesson"], ctx.user_id):
        raise UserError(LESSON_ALREADY_RECORDING)
    all_active = ctx.store.jobs(states=ACTIVE_STATES)
    if len(all_active) >= ctx.settings.max_active_jobs:
        raise UserError("Усі місця для запису зайняті. Спробуй пізніше.")
    if sum(j["user_id"] == ctx.user_id for j in all_active) >= ctx.settings.max_user_jobs:
        raise UserError("Досягнуто ліміту твоїх одночасних записів. Заверши один кнопкою «Завершити».")
    with_password(ctx.session["meeting"])
    job = {
        "id": ctx.session["id"],
        "user_id": ctx.user_id,
        "chat_id": ctx.chat_id,
        "state": "queued",
        "lesson": ctx.session["lesson"],
        "meeting": ctx.session["meeting"],
        "bot_name": name,
        "provider": "bbb" if ctx.session["meeting"]["platform"] == "bbb" else "vexa",
        "uploaded": {},
        "attempts": 0,
    }
    if plan:
        job["forum_plan"] = plan
    # Stable draft ID makes an accepted name button idempotent.
    if not ctx.store.job(job["id"]):
        ctx.jobs.append(job)
    code = ctx.session["lesson"]["code"]
    ctx.session.clear()
    return ctx.reply(
        f"🎬 Підключаю «{name}» до пари #{code}.\n\nПовідомлю, коли почнеться запис. "
        "Якщо є кімната очікування, організатор має впустити бота.\n\n"
        "Після завершення завантажу відео у матеріали цієї пари.",
        [[button("⏹ Завершити запис", f"stop:{job['id']}")]],
    )


async def resolve_lesson(ctx: DialogueContext, text: str, message_date: int | None) -> Reply:
    code = lesson_code(text)
    lesson = await lookup_lesson(ctx, code, message_date)
    ctx.session = {"id": uuid.uuid4().hex, "step": "link", "lesson": lesson}
    return ctx.reply(
        f"📚 Знайшов: {lesson['lesson_type_label']} #{code}\n{lesson['lesson_title']}\n"
        f"{lesson['lecturer_name']}\n\nДата пари: {lesson['recorded_at']}\n\n"
        "Надішли посилання на конференцію. Можна вставити все запрошення разом із рядком «Пароль: …»."
    )


async def lookup_lesson(ctx: DialogueContext, code: str, message_date: int | None) -> dict:
    if message_date:
        day = datetime.fromtimestamp(message_date, ZoneInfo("Europe/Kyiv")).date()
        week_start = (day - timedelta(days=day.weekday())).isoformat()
        lesson = await ctx.schedule.resolve(code, week_start=week_start)
    else:
        lesson = await ctx.schedule.resolve(code)
    if ctx.store.lesson_busy_by_other(lesson, ctx.user_id):
        raise UserError(LESSON_ALREADY_RECORDING)
    return lesson


def accept_link(ctx: DialogueContext, text: str) -> Reply:
    return accept_meeting(ctx, invitation(text, ctx.settings.bbb_hosts))


def accept_meeting(ctx: DialogueContext, meeting: dict) -> Reply:
    if meeting["platform"] == "bbb" and not ctx.settings.bbb_base:
        raise UserError("Запис BigBlueButton ще не налаштований адміністратором.")
    if meeting["platform"] != "bbb" and not ctx.settings.vexa_token:
        raise UserError("Локальний Vexa worker ще не налаштований адміністратором.")
    ctx.session.update(meeting=meeting, step="password_choice")
    message = f"🔗 Конференція: {PLATFORMS[meeting['platform']]}.\n\n"
    options = []
    if meeting["ambiguous_password"]:
        message += "У запрошенні кілька паролів. Вкажи потрібний окремо."
    elif meeting["password"]:
        message += "Знайшов окремий пароль у повідомленні. Використати його?"
        options.append(("✓ Використати знайдений пароль", "use_password"))
    elif meeting["embedded_password"]:
        message += "У посиланні вже є код доступу. Можна продовжити або ввести інший пароль."
    else:
        message += "Чи потрібен окремий пароль?"
    options.extend(
        [
            ("🔑 Ввести / змінити пароль", "password"),
            (
                "Продовжити з посиланням" if meeting["embedded_password"] else "Без пароля",
                "no_password",
            ),
        ]
    )
    return ctx.reply(message, ctx.controls(options))


def setup_action(ctx: DialogueContext, action: str) -> Reply:
    if ctx.session.get("step") == "password_choice":
        if action == "password":
            ctx.session["step"] = "password"
            return ctx.reply("🔑 Надішли пароль окремим повідомленням.")
        if action == "no_password":
            ctx.session["meeting"]["password"] = None
            return name_prompt(ctx)
        if action == "use_password" and ctx.session["meeting"].get("password"):
            with_password(ctx.session["meeting"])
            return name_prompt(ctx)
    if ctx.session.get("step") == "delivery_choice":
        name = ctx.session["recording_name"]
        if action == "site_only":
            return start_recording(ctx, name)
        if action == "publish":
            if ctx.store.hide_next_recording(ctx.user_id):
                return start_recording(ctx, name)
            plan = forum_plan(ctx.settings, ctx.session["lesson"])
            if not plan:
                raise UserError("Публікація в топіках більше недоступна. Можеш почати запис лише для сайту.")
            if plan != ctx.session["forum_plan"]:
                return prepare_recording(ctx, name)
            return start_recording(ctx, name, plan=plan)
    if ctx.session.get("step") == "name_choice":
        if action == "default":
            return prepare_recording(ctx, DEFAULT_NAME)
        if action == "rename":
            ctx.session["step"] = "name"
            return ctx.reply("👤 Надішли ім’я, з яким бот має зайти на цю пару.")
    raise UserError("Ця кнопка вже неактуальна. Скористайся останнім повідомленням.")
