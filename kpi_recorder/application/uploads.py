"""Prepare and upload saved recordings without ever rejoining a conference."""

from __future__ import annotations

import hashlib
import logging
import shutil
from collections.abc import Callable

import httpx

from ..config import Settings
from ..integrations.errors import RemoteError
from ..integrations.schedule import Schedule
from ..integrations.workers import Worker
from ..media import download, prepare
from ..parsing import UserError
from ..store import Store
from .forum import queue_forum_posts

logger = logging.getLogger("kpi_recorder.service")


async def upload_recording(
    job_id: str,
    provider: Worker,
    *,
    settings: Settings,
    store: Store,
    schedule: Schedule,
    client: httpx.AsyncClient,
    announce: Callable,
) -> None:
    job = store.job(job_id)
    job["state"] = "uploading"
    store.put_job(job)
    announce(job, "uploading", "Запис завершено. Готую відео для матеріалів пари.")
    folder = settings.data_dir / "media" / job_id
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        sources = await provider.recordings(job["provider_id"])
    except (RemoteError, UserError):
        # Provider URLs/media can expire while a failed upload still has a valid local original.
        sources = job.get("sources", [])
        if not sources or not all(
            source["id"] in job["uploaded"] or original_path(folder, source).exists() for source in sources
        ):
            raise
    job["sources"] = [
        {"id": source["id"], "worker": source.get("worker", job["provider"])} for source in sources
    ]
    store.put_job(job)
    for source in sources:
        source_id = source["id"]
        job = store.job(job_id)
        if source_id in job["uploaded"]:
            continue
        short_id = hashlib.sha256(source_id.encode()).hexdigest()[:16]
        filename = f"kpi-{job_id}-{short_id}.mp4"
        fields = job["lesson"]["upload_fields"]
        uploaded = await schedule.find_upload(fields["lesson_key"], filename)
        if not uploaded:
            original = original_path(folder, source)
            if not original.exists():
                await download(settings, source, original, client)
            media = await prepare(
                original,
                folder / (short_id + "-upload.mp4"),
                settings.max_upload_bytes,
            )
            upload_key = hashlib.sha256(f"{job_id}:{source_id}".encode()).hexdigest()
            try:
                uploaded = await schedule.upload(media, filename, fields, idempotency_key=upload_key)
            except RemoteError as exc:
                if exc.status != 409:
                    raise
                raise UserError(
                    "API розкладу відхилив повторне завантаження через конфлікт запису."
                ) from None
            if (job.get("forum_plan") or {}).get("video_max_bytes"):
                # A successful POST confirms these exact bytes. A filename lookup only confirms the link.
                job.setdefault("forum_media_sources", []).append(source_id)
        job["uploaded"][source_id] = {"id": uploaded["id"]}
        store.put_job(job)
    job.update(state="complete", error=None, retry_upload=False)
    job.pop("meeting", None)
    with store.atomic():
        queue_forum_posts(settings, store, schedule, job, folder)
        job.pop("forum_media_sources", None)
        store.put_job(job)
        announce(
            job,
            "complete",
            "Відео завантажено в матеріали пари.\n"
            + "\n".join(schedule.link(value["id"]) for value in job["uploaded"].values())
            + "\nТранскрипція з’явиться після обробки на сайті.",
        )
    shutil.rmtree(folder, ignore_errors=True)
    try:
        await provider.request("DELETE", f"/jobs/{job['provider_id']}/media")
    except RemoteError:
        logger.warning("Worker cache cleanup deferred for %s", job_id)


def original_path(folder, source):
    short_id = hashlib.sha256(source["id"].encode()).hexdigest()[:16]
    return folder / (short_id + ".mkv")
