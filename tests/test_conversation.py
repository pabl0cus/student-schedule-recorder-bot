import json
from dataclasses import replace
from unittest.mock import AsyncMock

from kpi_recorder.config import DEFAULT_NAME
from kpi_recorder.conversation import Conversation
from kpi_recorder.presentation import HELP_TEXT, WELCOME_TEXT
from kpi_recorder.store import Store


def update(number, *, text="", callback="", user_id=123):
    message = {
        "message_id": number,
        "chat": {"id": user_id, "type": "private"},
        "from": {"id": user_id},
        "text": text,
    }
    result = {"update_id": number, "message": message}
    if callback:
        result = {
            "update_id": number,
            "callback_query": {
                "id": str(number),
                "from": {"id": user_id},
                "message": message,
                "data": callback,
            },
        }
    return result


def last_message(store):
    return json.loads(
        store.db.execute("SELECT payload FROM outbox ORDER BY rowid DESC LIMIT 1").fetchone()[0]
    )


async def test_complete_dialog_default_name_and_duplicate_button(settings, store, lesson):
    schedule = AsyncMock()
    schedule.resolve.return_value = lesson
    dialog = Conversation(settings, store, schedule)
    await dialog.handle(
        update(1, text="Лекція\n#8849\nКомп'ютерна дискретна математика\nМатеріали\n0 матеріалів")
    )
    assert "Сергієнко" in last_message(store)["text"]
    await dialog.handle(update(2, text="https://zoom.us/j/123\nПароль: abc"))
    session_id = store.session(123)["id"]
    assert "Знайшов окремий пароль" in last_message(store)["text"]
    await dialog.handle(update(3, callback=f"s:{session_id}:use_password"))
    assert DEFAULT_NAME in last_message(store)["text"]
    callbacks = [
        b["callback_data"] for row in last_message(store)["reply_markup"]["inline_keyboard"] for b in row
    ]
    assert f"s:{session_id}:default" in callbacks
    assert f"s:{session_id}:rename" in callbacks
    assert f"s:{session_id}:cancel" in callbacks
    await dialog.handle(update(4, callback=f"s:{session_id}:default"))
    await dialog.handle(update(5, callback=f"s:{session_id}:default"))
    jobs = store.jobs()
    assert len(jobs) == 1
    assert jobs[0]["bot_name"] == DEFAULT_NAME
    assert jobs[0]["lesson"]["upload_fields"] == lesson["upload_fields"]
    assert jobs[0]["meeting"]["password"] == "abc"
    assert store.session(123) == {}
    schedule.resolve.assert_awaited_once_with("8849")


async def test_custom_name_and_prompt_again_next_lesson(settings, store, lesson):
    schedule = AsyncMock()
    schedule.resolve.return_value = lesson
    dialog = Conversation(settings, store, schedule)
    await dialog.handle(update(1, text="#8849"))
    await dialog.handle(update(2, text="https://meet.google.com/abc-defg-hij"))
    sid = store.session(123)["id"]
    await dialog.handle(update(3, callback=f"s:{sid}:no_password"))
    await dialog.handle(update(4, callback=f"s:{sid}:rename"))
    await dialog.handle(update(5, text="Запис ІМ-61"))
    assert store.jobs()[0]["bot_name"] == "Запис ІМ-61"
    await dialog.handle(update(6, text="#8849"))
    await dialog.handle(update(7, text="https://meet.google.com/abc-defg-hij"))
    sid2 = store.session(123)["id"]
    await dialog.handle(update(8, callback=f"s:{sid2}:no_password"))
    assert DEFAULT_NAME in last_message(store)["text"]
    assert "Запис ІМ-61" not in last_message(store)["text"]


async def test_password_in_separate_message(settings, store, lesson):
    schedule = AsyncMock()
    schedule.resolve.return_value = lesson
    dialog = Conversation(settings, store, schedule)
    await dialog.handle(update(1, text="#8849"))
    await dialog.handle(update(2, text="https://zoom.us/j/123"))
    sid = store.session(123)["id"]
    await dialog.handle(update(3, callback=f"s:{sid}:password"))
    await dialog.handle(update(4, text="123456"))
    assert store.session(123)["meeting"]["password"] == "123456"
    assert store.session(123)["step"] == "name_choice"


async def test_kpi_bbb_dialog_creates_bbb_job(settings, store, lesson):
    settings = replace(settings, bbb_hosts=("bbb.comsys.kpi.ua",))
    schedule = AsyncMock()
    schedule.resolve.return_value = lesson
    dialog = Conversation(settings, store, schedule)
    await dialog.handle(update(1, text="#8849"))
    await dialog.handle(update(2, text="https://bbb.comsys.kpi.ua/rooms/qe8-xvo-kpm-r6p/join"))
    assert "BigBlueButton" in last_message(store)["text"]
    sid = store.session(123)["id"]
    await dialog.handle(update(3, callback=f"s:{sid}:no_password"))
    assert DEFAULT_NAME in last_message(store)["text"]
    await dialog.handle(update(4, callback=f"s:{sid}:default"))
    job = store.jobs()[0]
    assert job["provider"] == "bbb"
    assert job["bot_name"] == DEFAULT_NAME
    assert job["meeting"]["platform"] == "bbb"


async def test_session_survives_restart(settings, tmp_path, lesson):
    schedule = AsyncMock()
    schedule.resolve.return_value = lesson
    first = Store(tmp_path / "restart.sqlite3")
    await Conversation(settings, first, schedule).handle(update(1, text="#8849"))
    sid = first.session(123)["id"]
    first.close()
    second = Store(tmp_path / "restart.sqlite3")
    try:
        await Conversation(settings, second, schedule).handle(update(2, text="https://zoom.us/j/123"))
        assert second.session(123)["id"] == sid
        assert second.session(123)["step"] == "password_choice"
    finally:
        second.close()


async def test_unauthorized_user_and_other_users_job(settings, store, lesson, job):
    schedule = AsyncMock()
    dialog = Conversation(settings, store, schedule)
    await dialog.handle(update(1, text="#8849", user_id=456))
    schedule.resolve.assert_not_awaited()
    assert not store.jobs()
    job.update(user_id=456, state="active")
    store.put_job(job)
    await dialog.handle(update(2, callback=f"stop:{job['id']}"))
    assert store.job(job["id"])["state"] == "active"


async def test_cancel_draft_does_not_stop_recording(settings, store, job):
    store.put_job(job)
    await Conversation(settings, store, AsyncMock()).handle(update(1, text="/cancel"))
    assert store.job(job["id"])["state"] == "queued"


async def test_stop_queued_job_clears_invitation(settings, store, job):
    store.put_job(job)
    await Conversation(settings, store, AsyncMock()).handle(update(1, callback=f"stop:{job['id']}"))
    result = store.job(job["id"])
    assert result["state"] == "cancelled"
    assert "meeting" not in result


async def test_delayed_telegram_code_uses_original_kyiv_week(settings, store, lesson):
    schedule = AsyncMock()
    schedule.resolve.return_value = lesson
    message = update(1, text="#8849")
    message["message"]["date"] = 1788732000
    message["message"]["forward_origin"] = {"date": 1788346800}
    await Conversation(settings, store, schedule).handle(message)
    schedule.resolve.assert_awaited_once_with("8849", week_start="2026-08-31")


def callbacks(store):
    return [b["callback_data"] for row in last_message(store)["reply_markup"]["inline_keyboard"] for b in row]


async def test_start_help_and_new_recording_work_without_management_commands(settings, store, lesson):
    schedule = AsyncMock()
    schedule.resolve.return_value = lesson
    dialog = Conversation(settings, store, schedule)
    await dialog.handle(update(1, text="/start"))
    assert last_message(store)["text"] == WELCOME_TEXT
    assert "_photo_asset" not in last_message(store)
    assert callbacks(store) == ["nav:new"]
    await dialog.handle(update(2, callback="nav:new"))
    assert "Надішли код пари" in last_message(store)["text"]
    await dialog.handle(update(3, text="#8849"))
    session = store.session(123)
    await dialog.handle(update(4, callback="nav:help"))
    assert store.session(123) == session
    assert last_message(store)["text"] == HELP_TEXT
    assert last_message(store)["_photo_asset"] == "lesson_code"
    await dialog.handle(update(5, text="/help"))
    assert store.session(123) == session
    assert last_message(store)["_photo_asset"] == "lesson_code"
    buttons = [b["text"] for row in last_message(store)["reply_markup"]["inline_keyboard"] for b in row]
    assert buttons == ["✕ Скасувати"]
    await dialog.handle(update(6, callback="nav:status"))
    assert store.session(123) == session
    await dialog.handle(update(7, text="https://meet.google.com/abc-defg-hij"))
    assert store.session(123)["step"] == "password_choice"


async def test_cancel_button_does_not_stop_recording_and_stale_cancel_keeps_new_draft(
    settings, store, lesson, job
):
    store.put_job(job)
    schedule = AsyncMock()
    schedule.resolve.return_value = lesson
    dialog = Conversation(settings, store, schedule)
    await dialog.handle(update(1, text="#8849"))
    old_id = store.session(123)["id"]
    await dialog.handle(update(2, callback=f"s:{old_id}:cancel"))
    assert store.session(123) == {}
    assert store.job(job["id"])["state"] == "queued"
    await dialog.handle(update(3, text="#8849"))
    current = store.session(123)
    await dialog.handle(update(4, callback=f"s:{old_id}:cancel"))
    assert store.session(123) == current
    assert f"s:{current['id']}:cancel" in callbacks(store)


async def test_status_buttons_stop_or_retry_only_the_selected_recording(settings, store, job):
    active = {**job, "state": "active"}
    failed = {**job, "id": "c" * 32, "state": "failed", "retry_upload": True}
    foreign = {**job, "id": "d" * 32, "user_id": 456, "chat_id": 456, "state": "active"}
    for value in (active, failed, foreign):
        store.put_job(value)
    dialog = Conversation(settings, store, AsyncMock())
    await dialog.handle(update(1, callback="nav:status"))
    assert f"stop:{active['id']}" in callbacks(store)
    assert f"retry:{failed['id']}" in callbacks(store)
    assert foreign["id"] not in last_message(store)["text"]
    assert all(foreign["id"] not in value for value in callbacks(store))
    await dialog.handle(update(2, callback=f"retry:{failed['id']}"))
    assert store.job(failed["id"])["state"] == "ready"
    assert store.job(active["id"])["state"] == "active"
    await dialog.handle(update(3, callback=f"stop:{active['id']}"))
    assert store.job(active["id"])["state"] == "stop_requested"
    assert store.job(foreign["id"])["state"] == "active"


async def test_error_keeps_navigation_and_current_draft(settings, store, lesson):
    schedule = AsyncMock()
    schedule.resolve.return_value = lesson
    dialog = Conversation(settings, store, schedule)
    await dialog.handle(update(1, text="#8849"))
    session = store.session(123)
    await dialog.handle(update(2, text="invalid link"))
    assert store.session(123) == session
    assert "nav:help" not in callbacks(store)
    assert "nav:status" not in callbacks(store)
    assert f"s:{session['id']}:cancel" in callbacks(store)


async def test_help_photo_not_sent_to_unauthorized_user(settings, store):
    await Conversation(settings, store, AsyncMock()).handle(update(1, text="/help", user_id=456))
    assert "_photo_asset" not in last_message(store)
    assert "Доступ до бота" in last_message(store)["text"]
