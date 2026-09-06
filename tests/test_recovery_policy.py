import asyncio
import copy
import json
from dataclasses import replace
from unittest.mock import AsyncMock

import httpx
import pytest

from kpi_recorder.clients import RemoteError, Schedule
from kpi_recorder.service import Service


async def test_bbb_waits_for_its_worker_instead_of_failing_second_job(settings, store, job):
    first = {**job, "provider": "bbb", "state": "active", "worker_url": settings.bbb_base}
    second = {**copy.deepcopy(job), "id": "c" * 32, "provider": "bbb"}
    store.put_job(first)
    store.put_job(second)
    async with httpx.AsyncClient() as client:
        service = Service(settings, store, client)
        service.bbb.create = AsyncMock(return_value={"id": second["id"]})
        await service.process(second["id"])
        assert store.job(second["id"])["state"] == "queued"
        service.bbb.create.assert_not_awaited()
        first["state"] = "complete"
        store.put_job(first)
        await service.process(second["id"])
        assert store.job(second["id"])["state"] == "active"
        service.bbb.create.assert_awaited_once()


async def test_missing_job_after_lost_create_is_never_created_again(settings, store, job):
    job.update(state="create_unknown", worker_url=settings.vexa_base)
    store.put_job(job)
    async with httpx.AsyncClient() as client:
        service = Service(settings, store, client)
        service.vexa.retrieve = AsyncMock(side_effect=RemoteError("vexa", 404))
        service.vexa.create = AsyncMock()
        for _ in range(3):
            await service.process(job["id"])
        result = store.job(job["id"])
        assert result["state"] == "needs_review"
        assert result["resume_state"] == "create_unknown"
        assert result["worker_url"] == settings.vexa_base
        service.vexa.create.assert_not_awaited()
        callbacks = [
            button["callback_data"]
            for row in store.pending_messages()
            for buttons in json.loads(row["payload"])["reply_markup"]["inline_keyboard"]
            for button in buttons
        ]
        assert f"recover:{job['id']}" in callbacks


async def test_permanent_stop_error_keeps_reservation_for_manual_recovery(settings, store, job):
    job.update(state="stop_requested", provider_id=job["id"])
    store.put_job(job)
    async with httpx.AsyncClient() as client:
        service = Service(settings, store, client)
        service.vexa.stop = AsyncMock(side_effect=RemoteError("vexa", 401))
        for _ in range(3):
            await service.process(job["id"])
    assert store.job(job["id"])["state"] == "needs_review"
    assert store.job(job["id"])["resume_state"] == "stop_requested"


async def test_unhealthy_worker_skipped_for_new_job_but_existing_owner_preserved(settings, store, job):
    settings = replace(settings, vexa_workers=(settings.vexa_base, "http://vexa-2:8095"))
    store.put_job(job)
    async with httpx.AsyncClient() as client:
        service = Service(settings, store, client)
        service.unavailable_workers.add(settings.vexa_base)
        secondary = service.vexa_workers[settings.vexa_workers[1]]
        secondary.create = AsyncMock(return_value={"id": job["id"]})
        await service.process(job["id"])
        assert store.job(job["id"])["worker_url"] == settings.vexa_workers[1]
        service.unavailable_workers.add(settings.vexa_workers[1])
        assert service.provider_for(store.job(job["id"])) is secondary


async def test_upload_cancellation_closes_network_operation(settings, tmp_path):
    media = tmp_path / "source.mp4"
    media.write_bytes(b"synthetic")
    entered, closed = asyncio.Event(), asyncio.Event()

    async def transport(request):
        assert b"synthetic" in await request.aread()
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            closed.set()

    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
        task = asyncio.create_task(Schedule(settings, client).upload(media, "test.mp4", {}))
        await asyncio.wait_for(entered.wait(), 1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert closed.is_set()
