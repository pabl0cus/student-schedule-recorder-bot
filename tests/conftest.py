from dataclasses import replace

import pytest

from kpi_recorder.config import Settings
from kpi_recorder.store import Store


@pytest.fixture
def settings(tmp_path):
    return replace(
        Settings(),
        data_dir=tmp_path,
        telegram_token="test-token",
        allowed_users=frozenset({123}),
        vexa_token="test-vexa",
        bbb_hosts=("bbb.example.edu",),
        bbb_base="http://bbb:8090",
        bbb_token="test-bbb",
    )


@pytest.fixture
def store(tmp_path):
    db = Store(tmp_path / "bot.sqlite3")
    yield db
    db.close()


@pytest.fixture
def lesson():
    key = "occ:" + "a" * 64
    return {
        "code": "8849",
        "week_start": "2026-08-31",
        "expires_at": "2026-09-07T00:00:00+03:00",
        "occurrence_id": key,
        "recorded_at": "2026-09-03",
        "starts_at": "2026-09-03T10:25:00+03:00",
        "lesson_title": "Комп'ютерна дискретна математика",
        "lesson_type": "lec",
        "lesson_type_label": "Лекція",
        "lecturer_name": "Сергієнко Анатолій Михайлович",
        "groups": [{"id": "6148", "name": "ІМ-61"}],
        "upload_fields": {
            "lesson_key": key,
            "lesson_title": "Комп'ютерна дискретна математика",
            "scope_label": "Група ІМ-61",
            "recorded_at": "2026-09-03",
            "context_json": '{"lecturer_name":"Сергієнко Анатолій Михайлович","lesson_type":"lec"}',
        },
    }


@pytest.fixture
def job(lesson):
    return {
        "id": "b" * 32,
        "user_id": 123,
        "chat_id": 123,
        "state": "queued",
        "lesson": lesson,
        "meeting": {"url": "https://zoom.us/j/123456789", "platform": "zoom", "password": "abcd"},
        "bot_name": "КПІ Запис пар бот",
        "provider": "vexa",
        "uploaded": {},
        "attempts": 0,
    }
