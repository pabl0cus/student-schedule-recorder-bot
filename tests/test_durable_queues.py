import asyncio
import json
import sqlite3
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from kpi_recorder.application.transport import consume_updates, deliver_pending_messages
from kpi_recorder.clients import RemoteError
from kpi_recorder.store import Store


def update(number, chat=123):
    return {
        "update_id": number,
        "message": {
            "chat": {"id": chat, "type": "private"},
            "from": {"id": chat},
            "text": "private invitation",
        },
    }


def test_legacy_database_migrates_without_losing_pending_work(tmp_path):
    path = tmp_path / "legacy.sqlite3"
    db = sqlite3.connect(path)
    db.executescript("""
        CREATE TABLE inbox(id INTEGER PRIMARY KEY,payload TEXT NOT NULL,done INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE outbox(id TEXT PRIMARY KEY,chat_id INTEGER NOT NULL,payload TEXT NOT NULL,
                            sent INTEGER NOT NULL DEFAULT 0,next_attempt REAL NOT NULL DEFAULT 0);
    """)
    db.execute("INSERT INTO inbox(id,payload) VALUES (?,?)", (7, json.dumps(update(7))))
    db.execute(
        "INSERT INTO outbox(id,chat_id,payload) VALUES ('old',123,?)", (json.dumps({"text": "pending"}),)
    )
    db.commit()
    db.close()
    for _ in range(2):
        store = Store(path)
        assert store.next_update()["update_id"] == 7
        assert store.db.execute("SELECT chat_id FROM inbox").fetchone()[0] == 123
        assert store.pending_messages()[0]["id"] == "old"
        assert store.db.execute("PRAGMA quick_check").fetchone()[0] == "ok"
        store.close()


async def test_poison_update_does_not_block_other_chat_but_preserves_chat_order(store, settings):
    store.ingest([update(1), update(2), update(3, 456)])
    consumed = asyncio.Event()

    async def handle(item):
        if item["update_id"] == 1:
            raise ValueError("must not be logged or retained")
        assert item["update_id"] == 3
        store.update_done(3)
        consumed.set()

    conversation = SimpleNamespace(settings=settings, handle=handle)
    task = asyncio.create_task(consume_updates(AsyncMock(), store, conversation))
    try:
        await asyncio.wait_for(consumed.wait(), 1)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    assert store.next_update() is None  # Update 2 waits for update 1 in its own chat.
    assert not store.inbox.failed(1, "ValueError")
    assert store.inbox.failed(1, "ValueError")
    assert store.next_update()["update_id"] == 2
    failed = store.db.execute("SELECT * FROM inbox WHERE id=1").fetchone()
    assert failed["failed_at"] and failed["payload"] == "{}" and failed["last_error"] == "ValueError"


def test_corrupt_inbox_is_quarantined_and_offset_never_moves_back(store):
    store.ingest([update(10), update(11, 456)])
    store.ingest([update(2)])
    assert store.offset() == 12
    store.db.execute("UPDATE inbox SET payload='broken' WHERE id IN (2,10)")
    assert store.next_update()["update_id"] == 11
    assert store.db.execute("SELECT count(*) FROM inbox WHERE failed_at IS NOT NULL").fetchone()[0] == 2


@pytest.mark.parametrize(
    "error", [RemoteError("Telegram", 400), RemoteError("Telegram", 403), OSError("private")]
)
async def test_failed_delivery_is_not_marked_sent_and_other_chat_continues(store, error):
    store.emit("failed", 123, "one")
    store.emit("ok", 456, "two")
    telegram = SimpleNamespace(send=AsyncMock(side_effect=[error, {"message_id": 1}]))
    await deliver_pending_messages(telegram, store)
    rows = {row["id"]: row for row in store.db.execute("SELECT * FROM outbox")}
    assert rows["failed"]["sent"] == 0 and rows["failed"]["failed_at"]
    assert rows["ok"]["sent"] == 1 and rows["ok"]["failed_at"] is None
    store.prune()
    assert store.db.execute("SELECT id FROM outbox").fetchone()[0] == "failed"
    assert "private" not in rows["failed"]["last_error"]


async def test_rate_limit_pauses_all_delivery_including_new_messages_after_restart(tmp_path):
    path = tmp_path / "queue.sqlite3"
    store = Store(path)
    store.emit("one", 123, "one")
    store.emit("two", 456, "two")
    telegram = SimpleNamespace(send=AsyncMock(side_effect=RemoteError("Telegram", 429, retry_after=120)))
    await deliver_pending_messages(telegram, store)
    telegram.send.assert_awaited_once()
    store.close()
    store = Store(path)
    try:
        store.emit("new", 789, "new")
        assert not store.pending_messages()
        assert store.db.execute("SELECT sent FROM outbox WHERE id='one'").fetchone()[0] == 0
    finally:
        store.close()


def test_long_messages_are_durable_parts_with_valid_entities_and_last_buttons(store):
    text = "🎓 " + "текст " * 2000 + "https://example.org/" + "x" * 5000
    buttons = [[{"text": "Cancel", "callback_data": "cancel"}]]
    store.emit("long", 123, text, buttons)
    store.emit("long", 123, text, buttons)
    parts = [json.loads(row[0]) for row in store.db.execute("SELECT payload FROM outbox ORDER BY rowid")]
    assert len(parts) > 1
    assert "".join(part["text"] for part in parts) == text
    assert parts[-1]["reply_markup"]["inline_keyboard"] == buttons
    assert all("reply_markup" not in part for part in parts[:-1])
    for part in parts:
        units = len(part["text"].encode("utf-16-le")) // 2
        assert units <= 4096
        assert all(0 <= e["offset"] < e["offset"] + e["length"] <= units for e in part.get("entities", []))
    assert len(store.pending_messages()) == 1
