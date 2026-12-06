import hashlib
import json
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from kpi_recorder.clients import RemoteError, Schedule, Vexa
from kpi_recorder.service import Service


async def test_recording_notifications_include_controls_and_plain_text(settings, store, job):
    job["state"] = "active"
    async with httpx.AsyncClient() as client:
        Service(settings, store, client).announce(job, "recording", "Запис конференції почався.")
    payload = json.loads(store.pending_messages()[0]["payload"])
    assert "Запис конференції почався." in payload["text"]
    assert payload["entities"][0]["type"] == "bold"
    actions = [b["callback_data"] for row in payload["reply_markup"]["inline_keyboard"] for b in row]
    assert f"stop:{job['id']}" in actions
    assert "nav:new" in actions
    assert "nav:status" not in actions
    assert "nav:help" not in actions


async def test_vexa_current_api_contract(settings, job):
    seen = []

    def transport(request):
        import json

        seen.append(json.loads(request.content))
        assert request.headers["Authorization"] == "Bearer test-vexa"
        assert request.method == "PUT"
        assert request.url.path == f"/jobs/{job['id']}"
        return httpx.Response(201, json={"id": "provider-1"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
        result = await Vexa(settings, client).create(job)
    assert result["id"] == "provider-1"
    assert seen[0]["url"] == job["meeting"]["url"]
    assert seen[0]["password"] == "abcd"
    assert seen[0]["bot_name"] == job["bot_name"]


async def test_uncertain_create_is_reconciled_without_second_bot(settings, store, job):
    store.put_job(job)
    async with httpx.AsyncClient() as client:
        service = Service(settings, store, client)
        service.vexa.create = AsyncMock(side_effect=RemoteError("Vexa"))
        await service.process(job["id"])
        assert store.job(job["id"])["state"] == "create_unknown"
        service.vexa.retrieve = AsyncMock(return_value={"id": job["id"], "state": "recording"})
        service.vexa.create.reset_mock()
        await service.process(job["id"])
        assert store.job(job["id"])["state"] == "active"
        service.vexa.retrieve.assert_awaited_once_with(job["id"])
        service.vexa.create.assert_not_awaited()


async def test_create_response_cannot_overwrite_early_done(settings, store, job):
    store.put_job(job)
    async with httpx.AsyncClient() as client:
        service = Service(settings, store, client)

        async def create(_):
            current = store.job(job["id"])
            current["state"] = "stop_requested"
            store.put_job(current)
            return {"id": "provider-1"}

        service.vexa.create = create
        await service.process(job["id"])
        assert store.job(job["id"])["state"] == "stop_requested"


async def test_ready_upload_uses_saved_occurrence_after_code_expires(settings, store, job, tmp_path):
    job.update(state="ready", provider_id="provider-1")
    store.put_job(job)
    media = tmp_path / "video.mp4"
    media.write_bytes(b"sample-video")
    async with httpx.AsyncClient() as client:
        service = Service(settings, store, client)
        service.vexa.recordings = AsyncMock(
            return_value=[{"id": "rec1", "url": "https://s3.amazonaws.com/r"}]
        )
        service.schedule.resolve = AsyncMock(
            side_effect=AssertionError("Expired codes must never be re-resolved")
        )
        service.schedule.find_upload = AsyncMock(return_value=None)
        service.schedule.upload = AsyncMock(return_value={"id": "schedule-recording"})
        with (
            patch("kpi_recorder.application.uploads.download", new=AsyncMock()),
            patch("kpi_recorder.application.uploads.prepare", new=AsyncMock(return_value=media)),
        ):
            await service.process(job["id"])
        result = store.job(job["id"])
        assert result["state"] == "complete"
        assert "meeting" not in result
        assert service.schedule.upload.await_args.args[2] == job["lesson"]["upload_fields"]
        expected_key = hashlib.sha256(f"{job['id']}:rec1".encode()).hexdigest()
        assert service.schedule.upload.await_args.kwargs["idempotency_key"] == expected_key
        assert result["uploaded"] == {"rec1": {"id": "schedule-recording"}}


async def test_lost_upload_response_reconciles_existing_file_without_post(settings, store, job):
    job.update(state="ready", provider_id="provider-1")
    store.put_job(job)
    async with httpx.AsyncClient() as client:
        service = Service(settings, store, client)
        service.vexa.recordings = AsyncMock(
            return_value=[{"id": "rec1", "url": "https://s3.amazonaws.com/r"}]
        )
        service.schedule.find_upload = AsyncMock(return_value={"id": "already-saved"})
        service.schedule.upload = AsyncMock()
        await service.process(job["id"])
        assert store.job(job["id"])["state"] == "complete"
        expected = f"kpi-{job['id']}-{hashlib.sha256(b'rec1').hexdigest()[:16]}.mp4"
        service.schedule.find_upload.assert_awaited_once_with(job["lesson"]["occurrence_id"], expected)
        service.schedule.upload.assert_not_awaited()


async def test_multiple_recordings_retry_only_unuploaded_parts(settings, store, job):
    job.update(state="ready", provider_id="provider-1", uploaded={"rec1": {"id": "first"}})
    store.put_job(job)
    async with httpx.AsyncClient() as client:
        service = Service(settings, store, client)
        service.vexa.recordings = AsyncMock(
            return_value=[
                {"id": "rec1", "url": "https://s3.amazonaws.com/1"},
                {"id": "rec2", "url": "https://s3.amazonaws.com/2"},
            ]
        )
        service.schedule.find_upload = AsyncMock(return_value={"id": "second"})
        await service.process(job["id"])
        assert store.job(job["id"])["uploaded"] == {"rec1": {"id": "first"}, "rec2": {"id": "second"}}
        service.schedule.find_upload.assert_awaited_once()


async def test_schedule_lookup_failure_does_not_upload_duplicate(settings, store, job):
    job.update(state="ready", provider_id="provider-1")
    store.put_job(job)
    async with httpx.AsyncClient() as client:
        service = Service(settings, store, client)
        service.vexa.recordings = AsyncMock(
            return_value=[{"id": "rec1", "url": "https://s3.amazonaws.com/r"}]
        )
        service.schedule.find_upload = AsyncMock(side_effect=RemoteError("Schedule", 502))
        service.schedule.upload = AsyncMock()
        await service.process(job["id"])
        assert store.job(job["id"])["state"] == "ready"
        assert store.job(job["id"])["next_attempt"] > 0
        service.schedule.upload.assert_not_awaited()


@pytest.mark.parametrize(("key", "status"), [(None, 201), ("a" * 64, 201), ("a" * 64, 200), ("a" * 64, 409)])
async def test_schedule_upload_wire_format(settings, lesson, tmp_path, key, status):
    media = tmp_path / "file.mp4"
    media.write_bytes(b"mp4-test-body")
    captured = []

    def handle(request):
        captured.append(request.read())
        assert request.headers["origin"] == settings.schedule_origin
        assert request.headers["x-kpi-local-request"] == "1"
        assert request.url.path == "/recordings-api/recordings"
        assert request.headers.get("Idempotency-Key") == key
        return httpx.Response(status, json={"id": "r1"})

    kwargs = {} if key is None else {"idempotency_key": key}
    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        schedule = Schedule(settings, client)
        if status == 409:
            with pytest.raises(RemoteError, match="HTTP 409"):
                await schedule.upload(media, "video.mp4", lesson["upload_fields"], **kwargs)
        else:
            assert await schedule.upload(media, "video.mp4", lesson["upload_fields"], **kwargs) == {
                "id": "r1"
            }
    body = captured[0]
    for key, value in lesson["upload_fields"].items():
        assert f'name="{key}"'.encode() in body
        assert value.encode() in body
    assert b'filename="video.mp4"' in body and b"mp4-test-body" in body


async def test_late_stop_error_does_not_overwrite_done(settings, store, job):
    job.update(state="stop_requested", provider_id="provider-1")
    store.put_job(job)
    async with httpx.AsyncClient() as client:
        service = Service(settings, store, client)

        async def stop(_):
            current = store.job(job["id"])
            current["state"] = "ready"
            store.put_job(current)
            raise RemoteError("Vexa", 502)

        service.vexa.stop = stop
        await service.process(job["id"])
        assert store.job(job["id"])["state"] == "ready"


async def test_leave_failure_keeps_retrying_until_provider_confirms(settings, store, job):
    job.update(state="stop_requested", provider_id="provider-1", attempts=10)
    store.put_job(job)
    async with httpx.AsyncClient() as client:
        service = Service(settings, store, client)
        service.vexa.stop = AsyncMock(side_effect=RemoteError("Vexa", 502))
        await service.process(job["id"])
        assert store.job(job["id"])["state"] == "stop_requested"


async def test_retry_uses_local_media_after_provider_retention_expires(settings, store, job):
    job.update(state="ready", provider_id="provider-1", sources=[{"id": "rec1", "bbb": False}])
    store.put_job(job)
    folder = settings.data_dir / "media" / job["id"]
    folder.mkdir(parents=True)
    original = Service.original_path(folder, job["sources"][0])
    original.write_bytes(b"saved-local-original")
    async with httpx.AsyncClient() as client:
        service = Service(settings, store, client)
        service.vexa.recordings = AsyncMock(side_effect=RemoteError("Vexa", 404))
        service.schedule.find_upload = AsyncMock(return_value=None)
        service.schedule.upload = AsyncMock(return_value={"id": "recovered"})
        with patch("kpi_recorder.application.uploads.prepare", new=AsyncMock(return_value=original)):
            await service.process(job["id"])
        assert store.job(job["id"])["state"] == "complete"
        service.schedule.upload.assert_awaited_once()
