import hashlib
import json
from dataclasses import replace
from email import policy
from email.parser import BytesParser
from unittest.mock import AsyncMock

import httpx
import pytest
from test_conversation import callbacks, last_message, update

from kpi_recorder.application.forum import prune_forum_media
from kpi_recorder.application.transport import deliver_pending_messages
from kpi_recorder.config import Settings
from kpi_recorder.conversation import Conversation
from kpi_recorder.forum import ForumRoute, forum_plan, load_forum_routes
from kpi_recorder.service import Service
from kpi_recorder.store import LESSON_ALREADY_RECORDING, Store

CHAT = -1000000000001
LECTURES = 42
OTHER = 43
MP4 = b"synthetic MP4 bytes"
DEMO = ForumRoute(CHAT, LECTURES, "Demo lectures", frozenset({"sample-group"}), frozenset({"lec"}))


@pytest.fixture
def forum_settings(settings):
    return replace(settings, telegram_admin_users=frozenset({123}), forum_routes=(DEMO,))


def draft(store, lesson, *, user=123, sid="c" * 32):
    store.save_session(
        user,
        {
            "id": sid,
            "step": "name_choice",
            "lesson": lesson,
            "meeting": {
                "url": "https://zoom.us/j/123456789",
                "platform": "zoom",
                "password": "synthetic-invitation-secret",
            },
        },
    )
    return f"s:{sid}:default"


def forum_rows(store):
    return store.db.execute("SELECT * FROM outbox WHERE forum_job IS NOT NULL ORDER BY rowid").fetchall()


def test_routes_use_schedule_groups_and_lesson_types_without_duplicate_targets(forum_settings, lesson):
    routes = (
        DEMO,
        replace(DEMO, group_ids=frozenset({"other-demo"})),
        replace(DEMO, thread_id=OTHER, lesson_types=frozenset({"prac"})),
    )
    settings = replace(forum_settings, forum_routes=routes)
    lesson["groups"].append({"id": "other-demo", "name": "Demo B"})
    assert forum_plan(settings, lesson)["targets"] == [[CHAT, LECTURES, "Demo lectures"]]
    assert forum_plan(settings, {**lesson, "lesson_type": "prac"})["targets"][0][1] == OTHER
    assert forum_plan(settings, {**lesson, "lesson_type": "lab"}) is None


def test_explicit_forum_configuration_loads_without_leaking_destinations(monkeypatch, forum_settings):
    item = {
        "chat_id": CHAT,
        "thread_id": LECTURES,
        "label": DEMO.label,
        "group_ids": ["sample-group"],
        "lesson_types": ["lec"],
    }
    monkeypatch.setenv("TELEGRAM_FORUM_ROUTES_JSON", json.dumps([item]))
    monkeypatch.setenv("TELEGRAM_FORUM_VIDEO_MAX_BYTES", "50000000")
    monkeypatch.setenv("TELEGRAM_ADMIN_USER_IDS", "123")
    loaded = Settings.from_env()
    assert loaded.forum_routes == (DEMO,)
    assert loaded.forum_video_max_bytes == 50_000_000
    assert str(CHAT) not in repr(loaded)
    for bad_item in (
        {**item, "thread_id": True},
        {**item, "chat_id": 123},
        {**item, "group_ids": []},
        {**item, "lesson_types": ["other"]},
    ):
        with pytest.raises(ValueError, match="TELEGRAM_FORUM_ROUTES_JSON") as result:
            load_forum_routes(json.dumps([bad_item]))
        assert str(CHAT) not in str(result.value)
    with pytest.raises(ValueError, match="subset"):
        replace(forum_settings, telegram_admin_users=frozenset({456})).validate()


async def test_private_confirmation_is_required_and_cannot_authorize_reconfigured_routes(
    forum_settings, store, lesson
):
    first = Conversation(forum_settings, store, AsyncMock())
    await first.handle(update(1, callback=draft(store, lesson)))
    assert "Demo lectures" in last_message(store)["text"]
    assert not store.jobs()
    original_publish = callbacks(store)[0]

    changed = replace(forum_settings, forum_routes=(replace(DEMO, thread_id=OTHER, label="Demo other"),))
    second = Conversation(changed, store, AsyncMock())
    await second.handle(update(2, callback=original_publish))
    assert "Demo other" in last_message(store)["text"]
    assert not store.jobs()
    new_publish = callbacks(store)[0]
    assert original_publish != new_publish

    await second.handle(update(3, callback=original_publish))
    assert not store.jobs()
    await second.handle(update(4, callback=new_publish))
    [job] = store.jobs()
    assert job["forum_plan"]["targets"] == [[CHAT, OTHER, "Demo other"]]
    await second.handle(update(5, callback=new_publish))
    assert len(store.jobs()) == 1


async def test_site_only_and_group_messages_do_not_start_forum_publication(forum_settings, store, lesson):
    dialog = Conversation(forum_settings, store, AsyncMock())
    group = update(1, text="/hide")
    group["message"]["chat"].update(id=CHAT, type="supergroup", is_forum=True)
    group["message"]["message_thread_id"] = LECTURES
    await dialog.handle(group)
    assert not store.hide_next_recording(123)
    assert not store.pending_messages()

    await dialog.handle(update(2, callback=draft(store, lesson)))
    await dialog.handle(update(3, callback=callbacks(store)[1]))
    [job] = store.jobs()
    assert "forum_plan" not in job


async def test_hide_is_admin_only_one_shot_and_survives_restart(forum_settings, tmp_path, lesson):
    settings = replace(
        forum_settings, allowed_users=frozenset({123, 456}), max_active_jobs=3, max_user_jobs=3
    )
    path = tmp_path / "forum.sqlite3"
    first = Store(path)
    dialog = Conversation(settings, first, AsyncMock())
    await dialog.handle(update(1, text="/hide", user_id=456))
    assert "адміністратору" in last_message(first)["text"]
    forwarded = update(2, text="/hide")
    forwarded["message"]["forward_origin"] = {"type": "hidden_user"}
    await dialog.handle(forwarded)
    assert not first.hide_next_recording(123)

    await dialog.handle(update(3, callback=draft(first, lesson)))
    publish = callbacks(first)[0]
    await dialog.handle(update(4, text="/hide"))
    await dialog.handle(update(5, text="/hide"))
    assert first.hide_next_recording(123)
    first.close()

    store = Store(path)
    try:
        dialog = Conversation(settings, store, AsyncMock())
        await dialog.handle(update(6, callback=publish))
        [hidden] = store.jobs()
        assert hidden["hide_forum"]
        assert "forum_plan" not in hidden
        assert not store.hide_next_recording(123)
        await dialog.handle(update(7, callback=publish))
        await dialog.handle(update(8, callback=draft(store, lesson, sid="d" * 32)))
        next_id = store.session(123)["id"]
        await dialog.handle(update(9, callback=callbacks(store)[0]))
        assert store.job(next_id)["forum_plan"]["targets"][0][1] == LECTURES
        assert not store.job(next_id).get("hide_forum")
    finally:
        store.close()


async def test_rejected_or_cancelled_draft_and_duplicate_create_do_not_consume_hide(
    forum_settings, store, job
):
    settings = replace(forum_settings, allowed_users=frozenset({123, 456}))
    job.update(user_id=456, chat_id=456)
    store.put_job(job)
    dialog = Conversation(settings, store, AsyncMock())
    await dialog.handle(update(1, text="/hide"))
    await dialog.handle(update(2, callback=draft(store, job["lesson"])))
    assert LESSON_ALREADY_RECORDING in last_message(store)["text"]
    await dialog.handle(update(3, text="/cancel"))
    assert store.hide_next_recording(123)
    assert store.create_recording({**job, "user_id": 123}) is None
    assert store.hide_next_recording(123)


def test_hide_rolls_back_with_new_job(store, job):
    store.arm_hidden_recording(123)
    with pytest.raises(RuntimeError), store.atomic():
        assert store.create_recording(job)["hide_forum"]
        raise RuntimeError
    assert store.job(job["id"]) is None
    assert store.hide_next_recording(123)
    assert "hide_forum" not in job


async def complete_upload(settings, store, job, monkeypatch, *, hidden=False, reconciled=False):
    job.update(
        state="ready",
        provider_id="provider-fixture",
        forum_plan=forum_plan(settings, job["lesson"]),
        hide_forum=hidden,
    )
    store.put_job(job)

    async def prepare(source, target, limit):
        target.write_bytes(MP4)
        return target

    monkeypatch.setattr("kpi_recorder.application.uploads.prepare", prepare)
    monkeypatch.setattr("kpi_recorder.application.uploads.download", AsyncMock())
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: pytest.fail("unexpected HTTP"))
    ) as client:
        service = Service(settings, store, client)
        service.vexa.recordings = AsyncMock(return_value=[{"id": "fixture-source"}])
        service.vexa.request = AsyncMock()
        service.schedule.find_upload = AsyncMock(
            return_value={"id": "fixture-recording"} if reconciled else None
        )
        service.schedule.upload = AsyncMock(return_value={"id": "fixture-recording"})
        await service.upload(job["id"], service.vexa)
    assert store.job(job["id"])["state"] == "complete"


@pytest.mark.parametrize("mode", ["link", "video", "oversize", "missing", "rejected-size"])
async def test_topic_delivery_preserves_site_link_and_honors_media_limit(
    forum_settings, store, job, monkeypatch, mode
):
    limit = 0 if mode == "link" else len(MP4) - 1 if mode == "oversize" else len(MP4)
    settings = replace(forum_settings, forum_video_max_bytes=limit)
    await complete_upload(settings, store, job, monkeypatch)
    [queued] = forum_rows(store)
    path = settings.data_dir / "forum-media" / (queued["attachment"] or "unused")
    if mode == "missing":
        path.unlink()
    sent = []

    def mock_api(request):
        path = request.url.path.rsplit("/", 1)[-1]
        if path == "sendVideo":
            body = BytesParser(policy=policy.default).parsebytes(
                b"Content-Type: " + request.headers["content-type"].encode() + b"\r\n\r\n" + request.read()
            )
            parts = {
                part.get_param("name", header="content-disposition"): part.get_payload(decode=True)
                for part in body.iter_parts()
            }
            assert parts["video"] == MP4
            assert int(parts["chat_id"]) == CHAT
            assert int(parts["message_thread_id"]) == LECTURES
            text = parts["caption"].decode()
        else:
            fields = json.loads(request.content)
            if fields["chat_id"] == 123:
                return httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})
            assert fields["chat_id"] == CHAT and fields["message_thread_id"] == LECTURES
            assert fields["protect_content"] is True
            text = fields["text"]
        assert "/?recordingId=fixture-recording" in text
        assert "zoom.us" not in text and "password" not in text and "test-token" not in text
        sent.append(path)
        if mode == "rejected-size" and path == "sendVideo":
            return httpx.Response(413)
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 2}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(mock_api)) as client:
        telegram = Service(settings, store, client).telegram
        await deliver_pending_messages(telegram, store, settings)
        await deliver_pending_messages(telegram, store, settings)
    assert (
        sent
        == {
            "link": ["sendMessage"],
            "video": ["sendVideo"],
            "oversize": ["sendMessage"],
            "missing": ["sendMessage"],
            "rejected-size": ["sendVideo", "sendMessage"],
        }[mode]
    )
    assert forum_rows(store)[0]["sent"] == 1
    prune_forum_media(settings, store)
    assert not path.exists()


async def test_hidden_recording_with_stale_plan_uploads_to_site_without_queueing(
    forum_settings, store, job, monkeypatch
):
    await complete_upload(forum_settings, store, job, monkeypatch, hidden=True)
    assert not forum_rows(store)
    [notice] = [r for r in store.pending_messages() if r["chat_id"] == 123]
    assert notice["thread_id"] == 0
    assert store.job(job["id"])["uploaded"] == {"fixture-source": {"id": "fixture-recording"}}


@pytest.mark.parametrize("revoke", ["removed", "remapped", "user_removed", "was_dispatching"])
async def test_existing_outbox_revalidates_topic_and_never_replays_ambiguous_post(
    forum_settings, tmp_path, job, monkeypatch, revoke
):
    path = tmp_path / "forum.sqlite3"
    first = Store(path)
    await complete_upload(forum_settings, first, job, monkeypatch)
    [queued] = forum_rows(first)
    if revoke == "was_dispatching":
        first.outbox.start_dispatch(queued["id"])
    first.close()
    restarted = {
        "removed": replace(forum_settings, forum_routes=()),
        "remapped": replace(forum_settings, forum_routes=(replace(DEMO, thread_id=OTHER),)),
        "user_removed": replace(forum_settings, allowed_users=frozenset({456})),
        "was_dispatching": forum_settings,
    }[revoke]

    def mock_api(request):
        payload = json.loads(request.content)
        assert payload["chat_id"] == 123  # Only private notices may be sent.
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})

    reopened = Store(path)
    try:
        async with httpx.AsyncClient(transport=httpx.MockTransport(mock_api)) as client:
            await deliver_pending_messages(Service(restarted, reopened, client).telegram, reopened, restarted)
        [failed] = forum_rows(reopened)
        assert not failed["sent"] and failed["failed_at"]
        assert {
            "removed": "authorized",
            "remapped": "authorized",
            "user_removed": "disabled",
            "was_dispatching": "unconfirmed",
        }[revoke] in failed["last_error"]
    finally:
        reopened.close()


async def test_filename_reconciliation_queues_only_link(forum_settings, store, job, monkeypatch):
    settings = replace(forum_settings, forum_video_max_bytes=len(MP4))
    folder = settings.data_dir / "media" / job["id"]
    folder.mkdir(parents=True)
    short_id = hashlib.sha256(b"fixture-source").hexdigest()[:16]
    (folder / f"{short_id}-upload.mp4").write_bytes(MP4)
    await complete_upload(settings, store, job, monkeypatch, reconciled=True)
    [queued] = forum_rows(store)
    assert queued["attachment"] is None
    assert "/?recordingId=fixture-recording" in json.loads(queued["payload"])["text"]


async def test_flood_wait_keeps_attachment_and_rechecks_routes_on_retry(
    forum_settings, store, job, monkeypatch
):
    settings = replace(forum_settings, forum_video_max_bytes=len(MP4))
    await complete_upload(settings, store, job, monkeypatch)
    seen = []

    def mock_api(request):
        method = request.url.path.rsplit("/", 1)[-1]
        seen.append(method)
        if method == "sendVideo":
            return httpx.Response(
                429, json={"ok": False, "error_code": 429, "parameters": {"retry_after": 0}}
            )
        assert json.loads(request.content)["chat_id"] == 123
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(mock_api)) as client:
        telegram = Service(settings, store, client).telegram
        await deliver_pending_messages(telegram, store, settings)
        [deferred] = forum_rows(store)
        assert deferred["attempts"] == 1
        assert not deferred["dispatch_started"] and deferred["failed_at"] is None
        prune_forum_media(settings, store)
        assert (settings.data_dir / "forum-media" / deferred["attachment"]).is_file()
        await deliver_pending_messages(telegram, store, replace(settings, forum_routes=()))
    assert seen.count("sendVideo") == 1
    assert forum_rows(store)[0]["last_error"] == "forum destination no longer authorized"


async def test_rejected_topic_does_not_block_another_topic_of_same_forum(
    forum_settings, store, job, monkeypatch
):
    settings = replace(
        forum_settings, forum_routes=(DEMO, replace(DEMO, thread_id=OTHER, label="Demo other"))
    )
    await complete_upload(settings, store, job, monkeypatch)
    seen = []

    def mock_api(request):
        payload = json.loads(request.content)
        thread = payload.get("message_thread_id")
        if thread:
            seen.append(thread)
        if thread == LECTURES:
            return httpx.Response(403, json={"ok": False, "error_code": 403})
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(mock_api)) as client:
        await deliver_pending_messages(Service(settings, store, client).telegram, store, settings)
    rejected, delivered = forum_rows(store)
    assert seen == [LECTURES, OTHER]
    assert rejected["failed_at"] and delivered["sent"] == 1


async def test_old_group_queue_and_group_origin_never_disclose_private_status(forum_settings, store, job):
    store.emit("legacy-group-notice", CHAT, "old recording link")
    seen = []

    def transport(request):
        payload = json.loads(request.content)
        seen.append(payload)
        assert payload["chat_id"] == job["user_id"]
        assert "message_thread_id" not in payload
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
        service = Service(forum_settings, store, client)
        service.announce({**job, "chat_id": CHAT, "hide_forum": True}, "complete", "private status")
        await deliver_pending_messages(service.telegram, store, forum_settings)
    assert len(seen) == 1 and "private status" in seen[0]["text"]
    assert store.db.execute("SELECT failed_at FROM outbox WHERE id='legacy-group-notice'").fetchone()[0]
