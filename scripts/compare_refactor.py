"""Compare durable dialogue outputs with a pre-refactor source tree, without network access.

Usage: python scripts/compare_refactor.py /path/to/before
The baseline must contain kpi_recorder/. All databases are temporary.
"""

import asyncio
import copy
import importlib.util
import json
import sys
import tempfile
import uuid
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock, patch

from kpi_recorder.config import Settings
from kpi_recorder.conversation import Conversation
from kpi_recorder.store import Store

LESSON = {
    "code": "8849",
    "lesson_title": "Комп'ютерна дискретна математика <A&B> 🎓",
    "lesson_type_label": "Лекція",
    "lecturer_name": "Сергієнко Анатолій Михайлович",
    "recorded_at": "2026-09-03",
    "upload_fields": {"lesson_key": "occ:" + "a" * 64, "recorded_at": "2026-09-03"},
}
ZOOM = "https://zoom.us/j/123456789"
CASES = [
    ["/start", "/help", "#8849", ZOOM, "@no_password", "@default", "/status", "!stop", "/status"],
    ["#8849", ZOOM + "\nПароль: 12345", "@use_password", "@rename", "Ім’я <b>& 🎓", "/status"],
    ["#8849", ZOOM + "?pwd=abc", "@password", "Пароль: new+pass", "@default"],
    ["#8849", ZOOM + "?pwd=abc", "@no_password", "@default"],
    ["#8849", ZOOM + "\nПароль: one\nPassword: two", "@use_password", "other", "@default"],
    ["#8849", "https://meet.google.com/abc-defg-hij", "@password", "invalid", "@cancel", "/help"],
    ["#8849", "https://meet.google.com/abc-defg-hij", "@no_password", "@default"],
    ["#8849", "https://bbb.example.edu/rooms/test/join", "@password", "1234", "@rename", "Test"],
    ["#8849", "https://teams.microsoft.com/meet/123?p=old", "@password", "new", "@default"],
    ["#8849", "https://teams.microsoft.com/l/meetup-join/19%3Atest", "@password", "new", "@cancel"],
    ["#8849", "/help", "/status", "!nav:help", "!nav:status", "!s:stale:cancel", "@cancel", "/help"],
    ["", "/unknown", "8849", "http://zoom.us/j/123456789", "#9999", "/cancel", "!nav:new"],
    ["#8849", ZOOM, "@no_password", "@rename", "", "x\ny", "x" * 101, "/start"],
    ["/stop", "/retry", "!stop:missing", "!retry:missing", "!unknown", "/help@zapys_par_bot"],
    ["#8849", "https://example.com", ZOOM + " " + ZOOM, "@no_password", "@default", "@default"],
]


async def transcript(conversation_class, store_class, steps):
    with tempfile.TemporaryDirectory() as directory:
        folder = Path(directory)
        settings = replace(
            Settings(),
            data_dir=folder,
            allowed_users=frozenset({123}),
            vexa_token="test",
            bbb_base="http://bbb:8090",
            bbb_hosts=("bbb.example.edu",),
            max_active_jobs=8,
            max_user_jobs=8,
        )
        store = store_class(folder / "bot.sqlite3")
        schedule = AsyncMock()
        schedule.resolve.return_value = copy.deepcopy(LESSON)
        conversation = conversation_class(settings, store, schedule)
        snapshots = []
        try:
            for index, step in enumerate(steps, 1):
                message = {"from": {"id": 123}, "chat": {"id": 123, "type": "private"}, "date": 1788420300}
                if step.startswith(("@", "!")):
                    sid = store.session(123).get("id", "stale")
                    callback = f"s:{sid}:{step[1:]}" if step.startswith("@") else step[1:]
                    if callback == "stop":
                        callback += ":" + store.jobs()[0]["id"]
                    update = {
                        "callback_query": {
                            "id": str(index),
                            "from": {"id": 123},
                            "message": message,
                            "data": callback,
                        }
                    }
                else:
                    update = {"message": {**message, "text": step}}
                update["update_id"] = index
                store.ingest([update])
                with patch("uuid.uuid4", return_value=uuid.UUID(int=index)):
                    await conversation.handle(update)
                row = store.db.execute(
                    "SELECT payload FROM outbox WHERE id=?", (f"update:{index}",)
                ).fetchone()
                snapshots.append(
                    {
                        "input": step,
                        "session": store.session(123),
                        "jobs": store.jobs(),
                        "reply": json.loads(row[0]),
                        "offset": store.offset(),
                        "pending_update": store.next_update(),
                    }
                )
            return snapshots
        finally:
            store.close()


async def main():
    baseline = Path(sys.argv[1]).resolve() / "kpi_recorder"
    spec = importlib.util.spec_from_file_location("recorder_baseline", baseline / "__init__.py")
    package = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = package
    spec.loader.exec_module(package)
    from recorder_baseline.conversation import Conversation as BeforeConversation
    from recorder_baseline.store import Store as BeforeStore

    for case, steps in enumerate(CASES, 1):
        before = await transcript(BeforeConversation, BeforeStore, steps)
        after = await transcript(Conversation, Store, steps)
        for index, (expected, actual) in enumerate(zip(before, after, strict=True), 1):
            assert expected == actual, f"Dialogue {case}, update {index} differs: {steps[index - 1]}"
    print(f"Identical durable dialogue contracts: {len(CASES)} scenarios, {sum(map(len, CASES))} updates.")


if __name__ == "__main__":
    asyncio.run(main())
