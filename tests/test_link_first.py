from dataclasses import replace
from datetime import datetime
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import httpx
import pytest
from test_conversation import callbacks, last_message, update

from kpi_recorder.config import Settings
from kpi_recorder.conversation import Conversation
from kpi_recorder.integrations import schedule as schedule_module
from kpi_recorder.integrations.schedule import Schedule
from kpi_recorder.parsing import UserError

MEET = "https://meet.google.com/abc-defg-hij"
ZOOM = "https://zoom.us/j/123456789?pwd=example"


def catalog_entry(lesson):
    return {
        "code": lesson["code"],
        "occurrence_id": lesson["occurrence_id"],
        "week_start": lesson["week_start"],
        "date": lesson["recorded_at"],
        "label": "10:25 · Вступ до фізики · Лекція",
    }


@pytest.mark.parametrize("url,platform", [(MEET, "meet"), (ZOOM, "zoom")])
async def test_invitation_first_survives_cancel_and_restart(settings, store, lesson, url, platform):
    settings = replace(settings, schedule_groups={"sample-group": "ТЕСТ-01"})
    schedule = AsyncMock(spec=Schedule)
    schedule.today_lessons.return_value = [catalog_entry(lesson)]
    schedule.resolve.return_value = lesson
    dialog = Conversation(settings, store, schedule)
    await dialog.handle(update(1, text=url))
    assert "назву своєї групи" in last_message(store)["text"]
    await dialog.handle(update(2, text="тест-01"))
    assert "Обери пару" in last_message(store)["text"]
    assert store.preferred_group(123) == "sample-group"
    await dialog.handle(update(3, text="/cancel"))
    assert not store.session(123)

    dialog = Conversation(settings, store, schedule)
    await dialog.handle(update(4, text=url))
    assert "Обери пару" in last_message(store)["text"]
    await dialog.handle(update(5, callback=callbacks(store)[0]))
    schedule.resolve.assert_awaited_once_with(lesson["code"], week_start=lesson["week_start"])
    session = store.session(123)
    assert session["step"] == "password_choice"
    assert session["meeting"]["platform"] == platform
    assert "pending_meeting" not in session
    await dialog.handle(update(6, callback=f"s:{session['id']}:no_password"))
    await dialog.handle(update(7, callback=f"s:{session['id']}:default"))
    [job] = store.jobs()
    assert job["lesson"]["occurrence_id"] == lesson["occurrence_id"]
    assert job["meeting"]["url"] == url


async def test_unavailable_snapshot_keeps_invitation_and_accepts_code_card(settings, store, lesson):
    settings = replace(settings, schedule_groups={"sample-group": "ТЕСТ-01"})
    schedule = AsyncMock(spec=Schedule)
    schedule.today_lessons.side_effect = UserError("Розклад тимчасово недоступний.")
    schedule.resolve.return_value = lesson
    dialog = Conversation(settings, store, schedule)
    await dialog.handle(update(1, text=ZOOM + "\nПароль: test-access"))
    await dialog.handle(update(2, text="ТЕСТ-01"))
    assert "тимчасово недоступний" in last_message(store)["text"]
    await dialog.handle(update(3, callback=callbacks(store)[0]))
    await dialog.handle(update(4, text="Лекція\n#1234\nВступ до фізики"))
    assert store.session(123)["meeting"]["password"] == "test-access"


async def test_stale_group_keyboard_and_reassigned_code_are_rejected(settings, store, lesson):
    settings = replace(settings, schedule_groups={"sample-group": "ТЕСТ-01", "other-group": "ТЕСТ-02"})
    schedule = AsyncMock(spec=Schedule)
    schedule.today_lessons.return_value = [catalog_entry(lesson)]
    schedule.resolve.return_value = {**lesson, "occurrence_id": "occ:" + "c" * 64}
    dialog = Conversation(settings, store, schedule)
    await dialog.handle(update(1, text=MEET))
    await dialog.handle(update(2, text="ТЕСТ-01"))
    pair, _, change, _ = callbacks(store)
    await dialog.handle(update(3, callback=change))
    await dialog.handle(update(4, text="ТЕСТ-02"))
    await dialog.handle(update(5, callback=pair))
    assert "вже неактуальна" in last_message(store)["text"]
    schedule.resolve.assert_not_awaited()

    # A rejected callback leaves the draft usable through the last valid keyboard.
    session = store.session(123)
    await dialog.handle(update(7, callback=f"s:{session['id']}:pair0"))
    assert "Розклад змінився" in last_message(store)["text"]
    assert store.session(123)["pending_meeting"]["url"] == MEET


async def test_today_uses_kyiv_date_and_current_week_contract(settings, monkeypatch):
    class FixedClock(datetime):
        @classmethod
        def now(cls, tz):
            assert tz == ZoneInfo("Europe/Kyiv")
            return cls(2026, 8, 31, 0, 5, tzinfo=tz)

    monkeypatch.setattr(schedule_module, "datetime", FixedClock)
    base = {"time": "08:30:00", "name": "Physics", "type": "Lecture", "occurrenceId": "occ:test"}
    today = {**base, "dates": ["2026-08-31"], "lessonCode": {"value": "1234"}}

    def transport(request):
        assert request.url.path == "/recordings-api/schedule-snapshots/group/sample-group/2026-08-31/resolved"
        assert request.headers["authorization"] == "Bearer example-token"
        days = [
            {
                "day": "Пн",
                "pairs": [base, today, today, {**today, "dates": ["2026-09-07"]}],
            },
            {"day": "Вт", "pairs": [{**today, "occurrenceId": "occ:tomorrow", "dates": []}]},
        ]
        return httpx.Response(200, json={"schedule": {"days": days}})

    settings = replace(settings, schedule_token="example-token")
    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as http:
        [choice] = await Schedule(settings, http).today_lessons("sample-group")
    assert choice == {
        "code": "1234",
        "occurrence_id": "occ:test",
        "week_start": "2026-08-31",
        "date": "2026-08-31",
        "label": "08:30 · Physics · Lecture",
    }


@pytest.mark.parametrize("value", ['["group"]', '{"bad/path":"Test"}', '{"a":"Test","b":"TEST"}'])
def test_group_configuration_rejects_ambiguous_or_invalid_entries(monkeypatch, value):
    monkeypatch.setenv("SCHEDULE_GROUPS_JSON", value)
    with pytest.raises(ValueError, match="SCHEDULE_GROUPS_JSON"):
        Settings.from_env()
