import asyncio
import copy
from dataclasses import replace
from unittest.mock import AsyncMock

import httpx
import pytest

from kpi_recorder.clients import RemoteError
from kpi_recorder.media import download
from kpi_recorder.parsing import UserError
from kpi_recorder.service import Service

URLS = ("http://vexa:8095", "http://vexa-2:8095", "http://vexa-3:8095")


def jobs(store, job, count):
    result = []
    for i in range(count):
        item = copy.deepcopy(job)
        item["id"] = f"{i + 1:032x}"
        store.put_job(item)
        result.append(item)
    return result


@pytest.mark.parametrize("capacity", [3, 8])
async def test_parallel_creates_reserve_different_workers_before_network(settings, store, job, capacity):
    urls = (URLS[0],) + tuple(f"http://vexa-{i}:8095" for i in range(2, capacity + 1))
    settings = replace(settings, vexa_workers=urls)
    items = jobs(store, job, capacity + 1)
    barrier = asyncio.Event()
    entered = []
    async with httpx.AsyncClient() as client:
        service = Service(settings, store, client)
        for url, provider in service.vexa_workers.items():

            async def create(item, url=url):
                # Confirm the assignment is on disk while all creates are in flight.
                assert store.job(item["id"])["worker_url"] == url
                entered.append(url)
                if len(entered) == capacity:
                    barrier.set()
                await asyncio.wait_for(barrier.wait(), 3)
                return {"id": item["id"]}

            provider.create = create
        await asyncio.gather(*(service.process(item["id"]) for item in items))
    assert set(entered) == set(urls) and len(entered) == capacity
    assert all(store.job(item["id"])["state"] == "active" for item in items[:capacity])
    assert store.job(items[capacity]["id"])["state"] == "queued"
    assert "worker_url" not in store.job(items[capacity]["id"])


async def test_lost_create_and_restart_keep_original_worker(settings, store, job):
    settings = replace(settings, vexa_workers=URLS)
    job.update(state="create_unknown", worker_url=URLS[1])
    store.put_job(job)
    async with httpx.AsyncClient() as client:
        service = Service(settings, store, client)
        for _url, provider in service.vexa_workers.items():
            provider.retrieve = AsyncMock(return_value={"id": job["id"]})
        await service.process(job["id"])
    service.vexa_workers[URLS[1]].retrieve.assert_awaited_once()
    service.vexa_workers[URLS[0]].retrieve.assert_not_awaited()
    service.vexa_workers[URLS[2]].retrieve.assert_not_awaited()
    assert store.job(job["id"])["worker_url"] == URLS[1]


async def test_finished_worker_reused_while_upload_stays_on_previous_worker(settings, store, job):
    settings = replace(settings, vexa_workers=URLS)
    items = jobs(store, job, 4)
    for i, item in enumerate(items[:3]):
        item.update(state="active", worker_url=URLS[i], provider_id=item["id"])
        store.put_job(item)
    first = items[0]
    first["state"] = "ready"
    store.put_job(first)
    async with httpx.AsyncClient() as client:
        service = Service(settings, store, client)
        service.vexa_workers[URLS[0]].create = AsyncMock(return_value={"id": items[3]["id"]})
        await service.process(items[3]["id"])
        assert store.job(items[3]["id"])["worker_url"] == URLS[0]
        service.upload = AsyncMock()
        await service.process(first["id"])
        assert service.upload.await_args.args[1].base == URLS[0]


async def test_stop_and_media_download_use_assigned_worker(settings, store, job, tmp_path):
    settings = replace(settings, vexa_workers=URLS)
    job.update(state="stop_requested", worker_url=URLS[2], provider_id=job["id"])
    store.put_job(job)
    seen = []

    def handle(request):
        seen.append(request)
        assert request.url.host == "vexa-3"
        assert request.headers["Authorization"] == "Bearer test-vexa"
        if request.method == "GET":
            return httpx.Response(200, content=b"video-from-third-worker")
        return httpx.Response(200, json={"ok": True})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        service = Service(settings, store, client)
        await service.process(job["id"])
        source = (await service.provider_for(job).recordings(job["id"]))[0]
        target = tmp_path / "video.mkv"
        await download(settings, source, target, client)
    assert target.read_bytes() == b"video-from-third-worker"
    assert seen[0].url.path == f"/jobs/{job['id']}/stop"


async def test_legacy_active_job_reserves_primary_and_legacy_upload_routes_there(settings, store, job):
    settings = replace(settings, vexa_workers=URLS)
    items = jobs(store, job, 2)
    legacy = items[0]
    legacy.update(state="active", provider_id=legacy["id"])
    store.put_job(legacy)
    async with httpx.AsyncClient() as client:
        service = Service(settings, store, client)
        service.vexa_workers[URLS[1]].create = AsyncMock(return_value={"id": items[1]["id"]})
        await service.process(items[1]["id"])
        assert store.job(items[1]["id"])["worker_url"] == URLS[1]
        assert service.provider_for(legacy).base == URLS[0]


async def test_unavailable_worker_is_never_reassigned_after_uncertain_create(settings, store, job):
    settings = replace(settings, vexa_workers=URLS)
    store.put_job(job)
    async with httpx.AsyncClient() as client:
        service = Service(settings, store, client)
        service.vexa.create = AsyncMock(side_effect=RemoteError("Vexa"))
        await service.process(job["id"])
        assert store.job(job["id"])["state"] == "create_unknown"
        assert store.job(job["id"])["worker_url"] == URLS[0]


async def test_unknown_media_host_never_receives_worker_secret(settings, tmp_path):
    settings = replace(settings, vexa_workers=URLS)
    transport = AsyncMock()
    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
        with pytest.raises(UserError):
            await download(
                settings,
                {"worker": "vexa", "url": "http://vexa-3.evil:8095/jobs/a/media"},
                tmp_path / "file",
                client,
            )
    transport.assert_not_awaited()


async def test_completed_upload_cleans_its_own_worker(settings, store, job):
    settings = replace(settings, vexa_workers=URLS)
    job.update(state="ready", worker_url=URLS[2], provider_id=job["id"])
    store.put_job(job)
    async with httpx.AsyncClient() as client:
        service = Service(settings, store, client)
        for provider in service.vexa_workers.values():
            provider.request = AsyncMock(return_value={"ok": True})
        service.schedule.find_upload = AsyncMock(return_value={"id": "already-uploaded"})
        await service.process(job["id"])
    service.vexa_workers[URLS[2]].request.assert_awaited_once_with("DELETE", f"/jobs/{job['id']}/media")
    service.vexa_workers[URLS[0]].request.assert_not_awaited()
    assert store.job(job["id"])["state"] == "complete"
