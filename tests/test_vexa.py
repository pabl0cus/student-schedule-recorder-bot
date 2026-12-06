import asyncio
import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from kpi_recorder.clients import RemoteError
from kpi_recorder.vexa_worker import VexaAPI, VexaRecorder, create_app


def local_job(job):
    return {
        "id": job["id"],
        "state": "queued",
        "request": {
            "url": job["meeting"]["url"],
            "password": "new+password",
            "bot_name": job["bot_name"],
            "max_seconds": 600,
        },
    }


async def test_plan_and_spawn_contract_disables_paid_stt_and_keeps_password(job, tmp_path):
    seen = []
    spawned = False
    meeting = {"id": 42, "platform": "zoom", "native_meeting_id": "123456789", "status": "idle"}

    def handle(request):
        nonlocal spawned
        assert request.headers["X-API-Key"] == "local-key"
        if request.method == "POST":
            body = json.loads(request.content)
            seen.append((request.url.path, body))
            if request.url.path == "/bots":
                spawned = True
            return httpx.Response(201, json=meeting)
        return httpx.Response(200, json={**meeting, "status": "completed" if spawned else "idle"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        recorder = VexaRecorder(tmp_path, VexaAPI(client, "local-key"))
        item = local_job(job)
        recorder.save(item)
        recorder.finish = AsyncMock()
        await recorder.record(item)
    assert seen[0][0] == "/meetings"
    assert seen[0][1]["auto_join"] is False
    assert seen[0][1]["title"] == "kpi-job-" + job["id"]
    body = seen[1][1]
    assert body["transcribe_enabled"] is False and body["recording_enabled"] is False
    assert body["passcode"] == "new+password"
    assert body["meeting_url"].endswith("pwd=new%2Bpassword")
    assert body["bot_name"] == job["bot_name"]


@pytest.mark.parametrize("reason", ["everyone_left", "quiet_small_meeting"])
async def test_meet_auto_leave_stops_vexa_and_finishes_capture(job, tmp_path, monkeypatch, reason):
    import kpi_recorder.workers.vexa.session as worker

    clock = [0]
    counts = iter([2, 1, 1, 1] if reason == "everyone_left" else [6] + [5] * 11)
    if reason == "quiet_small_meeting":
        monkeypatch.setattr(worker, "AudioSilence", lambda: SimpleNamespace(silent_since=0))
    monkeypatch.setattr(worker, "participant_count", lambda *args: next(counts))
    # Keep asyncio's process-wide monotonic clock untouched.
    monkeypatch.setattr(worker, "time", SimpleNamespace(time=time.time, monotonic=lambda: clock[0]))

    async def advance(_):
        clock[0] += 60

    monkeypatch.setattr(worker.asyncio, "sleep", advance)
    api = AsyncMock()
    stopped = False
    meeting = {"id": 42, "platform": "google_meet", "native_meeting_id": "abc-defg-hij"}

    async def request(method, path, **kwargs):
        return {**meeting, "status": "completed" if stopped else "active"}

    async def stop(_):
        nonlocal stopped
        stopped = True

    api.request.side_effect = request
    api.stop.side_effect = stop
    process = SimpleNamespace(returncode=None, stdin=SimpleNamespace(write=lambda _: None, drain=AsyncMock()))

    async def wait():
        process.returncode = 0

    process.wait = AsyncMock(side_effect=wait)
    recorder = VexaRecorder(tmp_path, api)
    recorder.capture = AsyncMock(return_value=process)
    recorder.finish = AsyncMock()
    item = local_job(job)
    item["request"]["url"] = "https://meet.google.com/abc-defg-hij"
    item["request"]["password"] = None
    recorder.save(item)
    await recorder.record(item)
    assert item["stop_reason"] == reason
    api.stop.assert_awaited_once()
    process.wait.assert_awaited_once()
    recorder.finish.assert_awaited_once_with(item, None)
    spawn = next(c for c in api.request.await_args_list if c.args == ("POST", "/bots"))
    assert spawn.kwargs["json"]["automatic_leave"]["max_time_left_alone"] == 660000


async def test_lost_spawn_response_never_launches_twice(job, tmp_path):
    api = AsyncMock()
    meeting = {"id": 42, "platform": "zoom", "native_meeting_id": "123456789", "status": "idle"}
    api.request.side_effect = [
        meeting,
        meeting,
        RemoteError("Vexa"),
        {**meeting, "status": "completed"},
        {**meeting, "status": "completed"},
    ]
    recorder = VexaRecorder(tmp_path, api)
    recorder.finish = AsyncMock()
    item = local_job(job)
    recorder.save(item)
    with pytest.raises(RemoteError):
        await recorder.record(item)
    await recorder.record(recorder.read(job["id"]))
    assert len([c for c in api.request.await_args_list if c.args == ("POST", "/bots")]) == 1
    recorder.finish.assert_awaited_once()


async def test_lost_plan_is_found_by_own_title_without_duplicate_post(job, tmp_path):
    api = AsyncMock()
    api.find_plan.return_value = {"id": 99}
    recorder = VexaRecorder(tmp_path, api)
    item = local_job(job)
    item["plan_sent"] = time.time()
    recorder.save(item)
    await recorder.plan(item)
    api.request.assert_not_awaited()
    assert recorder.read(item["id"])["meeting_id"] == 99


async def test_stop_during_pending_api_response_wins_over_stale_save(job, tmp_path):
    recorder = VexaRecorder(tmp_path, AsyncMock())
    item = local_job(job)
    recorder.save(item)
    stop_request = recorder.read(item["id"])
    stop_request["stop_requested"] = True
    recorder.save(stop_request)
    item["state"] = "joining"
    recorder.save(item)
    assert recorder.read(item["id"])["stop_requested"]


async def test_restart_stops_existing_meeting_without_rejoin(job, tmp_path):
    api = AsyncMock()
    meeting = {"id": 42, "platform": "zoom", "native_meeting_id": "123456789", "status": "active"}
    api.request.side_effect = [meeting, meeting, {**meeting, "status": "completed"}]
    recorder = VexaRecorder(tmp_path, api)
    item = local_job(job)
    item.update(
        state="recording",
        meeting_id=42,
        plan_sent=time.time(),
        spawn_sent=time.time(),
        recording_started=time.time(),
        stop_requested=True,
    )
    recorder.save(item)
    recorder.capture = AsyncMock()
    recorder.finish = AsyncMock()
    await asyncio.wait_for(recorder.record(item), 5)
    api.stop.assert_awaited_once()
    recorder.capture.assert_not_awaited()
    assert all(c.args[0] == "GET" for c in api.request.await_args_list)


async def test_stop_endpoint_uses_platform_and_encoded_native_id():
    seen = []
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda r: seen.append(r) or httpx.Response(200, json={"status": "stopping"})
        )
    ) as client:
        await VexaAPI(client, "test").stop(
            {
                "id": 3,
                "platform": "teams",
                "native_meeting_id": "19:meeting_test@thread.v2",
                "status": "active",
            }
        )
    assert seen[0].method == "DELETE"
    assert b"19%3Ameeting_test%40thread.v2" in seen[0].url.raw_path


async def test_worker_auth_capacity_idempotency_and_cancel(job, tmp_path, monkeypatch):
    monkeypatch.setenv("VEXA_WORKER_TOKEN", "local-secret")
    monkeypatch.setenv("VEXA_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("MINIO_ENDPOINT", raising=False)
    monkeypatch.setattr("kpi_recorder.workers.vexa.api.provision_key", AsyncMock(return_value="test"))

    async def idle_loop(self):
        await asyncio.Event().wait()

    monkeypatch.setattr(VexaRecorder, "loop", idle_loop)
    app = create_app()
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://worker") as client:
            body = local_job(job)["request"]
            path = "/jobs/" + job["id"]
            assert (await client.put(path, json=body)).status_code == 401
            client.headers["Authorization"] = "Bearer local-secret"
            assert (await client.put(path, json={**body, "max_seconds": 7201})).status_code == 422
            first = await client.put(path, json=body)
            assert first.status_code == 200 and first.json()["state"] == "queued"
            assert (await client.put(path, json=body)).json() == first.json()
            assert (await client.put("/jobs/" + "c" * 32, json=body)).status_code == 409
            assert (await client.get(path + "/media")).status_code == 404
            assert "request" not in (await client.get(path)).json()
            assert (await client.post(path + "/stop")).status_code == 200
            assert (await client.put(path, json=body)).json()["state"] == "failed"
            assert "request" not in app.state.recorder.read(job["id"])


async def test_two_hour_limit_closes_existing_recording_without_new_spawn(job, tmp_path, monkeypatch):
    import kpi_recorder.workers.vexa.session as worker

    monkeypatch.setattr(worker, "time", SimpleNamespace(time=lambda: 8200, monotonic=lambda: 7200))
    api = AsyncMock()
    meeting = {"id": 42, "platform": "google_meet", "native_meeting_id": "abc-defg-hij", "status": "active"}
    api.request.side_effect = [meeting, meeting, {**meeting, "status": "completed"}]
    recorder = VexaRecorder(tmp_path, api)
    item = local_job(job)
    item["request"]["max_seconds"] = 10800  # Persisted old request also obeys the new ceiling.
    item.update(state="recording", meeting_id=42, plan_sent=1000, spawn_sent=1000, recording_started=1000)
    recorder.save(item)
    recorder.capture = AsyncMock()
    recorder.finish = AsyncMock()
    await recorder.record(item)
    assert item["request"]["max_seconds"] == 7200
    assert item["stop_reason"] == "duration_limit"
    recorder.capture.assert_not_awaited()
    api.stop.assert_awaited_once()
    assert all(c.args[0] == "GET" for c in api.request.await_args_list)
    recorder.finish.assert_awaited_once_with(item, None)


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        ({"reason": "zoom_requires_rtms"}, "Zoom RTMS"),
        ({"data": {"last_error": "zoom_web_join_unavailable: OPAQUE_FIXTURE"}}, "Вебвхід"),
    ],
)
async def test_zoom_refusal_finishes_without_capture_or_second_join(job, tmp_path, data, expected):
    api = AsyncMock()
    meeting = {"id": 42, "platform": "zoom", "native_meeting_id": "123456789", "status": "idle"}
    api.request.side_effect = [meeting, meeting, meeting, {**meeting, "status": "failed", **data}]
    recorder = VexaRecorder(tmp_path, api)
    recorder.capture = AsyncMock()
    item = local_job(job)
    recorder.save(item)
    await recorder.record(item)

    result = recorder.read(job["id"])
    assert result["state"] == "failed"
    assert expected in result["error"]
    assert "OPAQUE_FIXTURE" not in result["error"]
    recorder.capture.assert_not_awaited()
    assert sum(call.args == ("POST", "/bots") for call in api.request.await_args_list) == 1
