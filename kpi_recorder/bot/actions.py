"""Own-job controls and status views; cancelling a draft never stops a recording."""

from __future__ import annotations

from ..parsing import UserError
from ..store import ACTIVE_STATES, TERMINAL
from .context import DialogueContext, Reply
from .keyboards import job_actions

STATE_LABELS = {
    "queued": "у черзі на підключення",
    "creating": "підключення",
    "create_unknown": "перевіряємо результат підключення",
    "active": "підключається / у конференції",
    "in_waiting_room": "очікує допуску",
    "in_call_recording": "записує",
    "in_call_not_recording": "у конференції, запис ще не почався",
    "recording_permission_denied": "організатор не дозволив запис",
    "ready": "готує завантаження",
    "uploading": "завантажує запис",
    "stop_requested": "завершує участь",
    "stopping": "очікує готовності відео",
    "complete": "запис на сайті",
    "failed": "помилка",
    "cancelled": "скасовано",
    "needs_review": "потрібна перевірка підключення",
}


def cancel_setup(ctx: DialogueContext) -> Reply:
    ctx.session.clear()
    return ctx.reply(
        "✓ Налаштування скасовано. Можеш надіслати інший код. "
        "Для активного запису використовуй кнопку «Завершити» під повідомленням про запис."
    )


def show_status(ctx: DialogueContext, command: str) -> Reply:
    active = ctx.store.jobs(user_id=ctx.user_id, states=ACTIVE_STATES)
    selected = (
        active
        if command == "/stop"
        else active
        + ctx.store.jobs(
            user_id=ctx.user_id,
            states=TERMINAL,
            limit=5,
        )
    )
    if not selected:
        return ctx.reply("Активних записів немає. Надішли код пари.")
    lines, buttons = [], []
    for job in selected[:10]:
        status = job.get("provider_status") if job["state"] == "active" else job["state"]
        label = STATE_LABELS.get(status, STATE_LABELS.get(job["state"], job["state"]))
        lines.append(f"#{job['lesson']['code']} · {job['lesson']['lesson_title']}\n{label}\nID: {job['id']}")
        if job.get("error"):
            lines.append(job["error"])
        for uploaded in job.get("uploaded", {}).values():
            lines.append(ctx.schedule.link(uploaded["id"]))
        buttons.extend(job_actions(job))
    return ctx.reply("\n\n".join(lines), buttons)


def control_job(ctx: DialogueContext, action: str, job_id: str) -> Reply:
    job = ctx.store.job(job_id)
    if not job or job["user_id"] != ctx.user_id:
        raise UserError("Запис не знайдено.")
    if action == "recover":
        if job["state"] != "needs_review":
            raise UserError("Для цього запису перевірка підключення зараз недоступна.")
        job.update(state=job.pop("resume_state"), recovery_failures=0, next_attempt=0, error=None)
        ctx.jobs.append(job)
        return ctx.reply("Перевірю збережене підключення. Нову конференцію не запускатиму.")
    if action == "stop":
        if job["state"] == "queued":
            job["state"] = "cancelled"
            job.pop("meeting", None)
        elif job["state"] == "active":
            job["state"] = "stop_requested"
        else:
            return ctx.reply("Запит уже обробляється або запис завершено.")
        ctx.jobs.append(job)
        return ctx.reply("✓ Прийнято. Збережу записану частину, якщо запис уже почався.")
    if job["state"] != "failed" or not job.get("retry_upload"):
        raise UserError("Для цього запису повторне завантаження зараз недоступне.")
    job.update(state="ready", attempts=0, next_attempt=0)
    ctx.jobs.append(job)
    return ctx.reply("↻ Повторюю завантаження збереженого запису.")
