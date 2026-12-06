import copy
import json
from dataclasses import replace
from unittest.mock import AsyncMock

import pytest

from kpi_recorder.conversation import Conversation
from kpi_recorder.store import ACTIVE_STATES, LESSON_ALREADY_RECORDING, TERMINAL


def update(number, user, text="", callback=""):
    message = {"chat": {"id": user, "type": "private"}, "from": {"id": user}, "text": text}
    if callback:
        return {
            "update_id": number,
            "callback_query": {
                "id": str(number),
                "from": {"id": user},
                "message": message,
                "data": callback,
            },
        }
    return {"update_id": number, "message": message}


def last_text(store):
    return json.loads(
        store.db.execute("SELECT payload FROM outbox ORDER BY rowid DESC LIMIT 1").fetchone()[0]
    )["text"]


@pytest.mark.parametrize("state", ACTIVE_STATES)
def test_all_in_progress_states_block_other_users(store, job, state):
    job["state"] = state
    store.put_job(job)
    assert store.lesson_busy_by_other(job["lesson"], 456)
    assert not store.lesson_busy_by_other(job["lesson"], job["user_id"])


@pytest.mark.parametrize("state", TERMINAL)
def test_finished_or_failed_jobs_do_not_lock_lesson(store, job, state):
    job["state"] = state
    store.put_job(job)
    assert not store.lesson_busy_by_other(job["lesson"], 456)


def test_shared_groups_and_reused_short_codes(store, job):
    store.put_job(job)
    shared = copy.deepcopy(job["lesson"])
    shared["groups"] = [{"id": "other", "name": "ТЕСТ-02"}]
    assert store.lesson_busy_by_other(shared, 456)
    shared["occurrence_id"] = "occ:" + "c" * 64
    assert not store.lesson_busy_by_other(shared, 456)
    legacy = {"upload_fields": job["lesson"]["upload_fields"]}
    assert store.lesson_busy_by_other(legacy, 456)
    assert not store.lesson_busy_by_other({}, 456)


async def test_busy_lesson_is_rejected_immediately_on_code(settings, store, job):
    store.put_job(job)
    schedule = AsyncMock()
    schedule.resolve.return_value = job["lesson"]
    dialog = Conversation(replace(settings, allowed_users=frozenset({123, 456})), store, schedule)
    await dialog.handle(update(1, 456, "#1234"))
    assert LESSON_ALREADY_RECORDING in last_text(store)
    assert not store.session(456)
    assert len(store.jobs()) == 1


async def test_two_prepared_drafts_only_first_user_can_start(settings, store, job):
    config = replace(settings, allowed_users=frozenset({123, 456}), max_active_jobs=8, max_user_jobs=8)
    for user, sid in ((123, "a" * 32), (456, "c" * 32)):
        store.save_session(
            user, {"id": sid, "step": "name_choice", "lesson": job["lesson"], "meeting": job["meeting"]}
        )
    dialog = Conversation(config, store, AsyncMock())
    await dialog.handle(update(1, 123, callback="s:" + "a" * 32 + ":default"))
    await dialog.handle(update(2, 456, callback="s:" + "c" * 32 + ":default"))
    assert LESSON_ALREADY_RECORDING in last_text(store)
    assert len(store.jobs()) == 1 and store.jobs()[0]["user_id"] == 123


async def test_transaction_rechecks_a_conflict_after_draft_preparation(settings, store, job):
    store.put_job(job)
    other = copy.deepcopy(job)
    other.update(id="c" * 32, chat_id=456, user_id=456)
    dialog = Conversation(replace(settings, allowed_users=frozenset({123, 456})), store, AsyncMock())
    dialog.advance = AsyncMock(return_value=({}, "starting", None, [other]))
    await dialog.handle(update(1, 456, "test"))
    assert last_text(store) == LESSON_ALREADY_RECORDING
    assert store.job(other["id"]) is None
