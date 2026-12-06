"""Application composition and task lifecycle."""

from __future__ import annotations

import asyncio
import logging
import time

import httpx

from .application.availability import monitor_workers
from .application.forum import prune_forum_media
from .application.jobs import process_job
from .application.pool import provider_for, reserve_worker
from .application.transport import consume_updates, deliver_messages, poll_updates
from .application.uploads import original_path, upload_recording
from .clients import BBB, Schedule, Telegram, Vexa
from .config import Settings
from .conversation import Conversation
from .presentation import job_actions, navigation
from .runtime import supervise
from .store import Store

logger = logging.getLogger(__name__)


class Service:
    """Wire collaborators and own background tasks; policies live in application modules."""

    def __init__(self, settings: Settings, store: Store, client: httpx.AsyncClient):
        self.settings, self.store, self.client = settings, store, client
        self.telegram = Telegram(settings.telegram_token, client)
        self.schedule = Schedule(settings, client)
        self.vexa, self.bbb = Vexa(settings, client), BBB(settings, client)
        self.vexa_workers = {
            url: self.vexa if url == settings.vexa_base else Vexa(settings, client, base=url)
            for url in settings.vexa_urls
        }
        self.conversation = Conversation(settings, store, self.schedule)
        self.running: dict[str, asyncio.Task] = {}
        self.background: list[asyncio.Task] = []
        self.background_errors = {}
        self.unavailable_workers = set()
        self.media_slots = asyncio.Semaphore(1)

    def start(self):
        for job in self.store.jobs(states=("creating", "uploading")):
            job["state"] = "ready" if job["state"] == "uploading" else "create_unknown"
            job["next_attempt"] = time.time() + 90 if job["state"] == "ready" else 0
            self.store.put_job(job)
        self.background = [
            asyncio.create_task(supervise(loop, self.background_errors, loop.__name__))
            for loop in (
                self.poll,
                self.consume,
                self.notify,
                self.work,
                self.monitor,
            )
        ]

    async def close(self):
        tasks = self.background + list(self.running.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def work(self):
        last_prune = 0
        while True:
            for job_id, task in list(self.running.items()):
                if task.done():
                    # Exceptions are handled inside process; retrieve unexpected exceptions as well.
                    if not task.cancelled() and task.exception():
                        logger.error("Job task failed: %s", type(task.exception()).__name__)
                    del self.running[job_id]
            for job in self.store.jobs(
                states=("queued", "create_unknown", "ready", "stop_requested", "active")
            ):
                if job["id"] in self.running or job.get("next_attempt", 0) > time.time():
                    continue
                self.running[job["id"]] = asyncio.create_task(self.process(job["id"]))
            if time.time() - last_prune > 3600:
                self.store.prune()
                prune_forum_media(self.settings, self.store)
                last_prune = time.time()
            await asyncio.sleep(1)

    def announce(self, job: dict, key: str, text: str):
        icon = {"complete": "✅", "recording": "🔴", "joining": "🎬", "uploading": "📤"}.get(key, "💬")
        self.store.emit(
            f"job:{job['id']}:{key}",
            job["user_id"],
            f"{icon} #{job['lesson']['code']}:\n\n{text}",
            job_actions(job) + navigation(),
        )

    async def poll(self):
        await poll_updates(self.telegram, self.store)

    async def consume(self):
        await consume_updates(self.telegram, self.store, self.conversation)

    async def notify(self):
        await deliver_messages(self.telegram, self.store, self.settings)

    def reserve_worker(self, job: dict) -> bool:
        return reserve_worker(
            job,
            settings=self.settings,
            store=self.store,
            announce=self.announce,
            unavailable=self.unavailable_workers,
        )

    async def monitor(self):
        workers = dict(self.vexa_workers)
        if self.settings.bbb_base:
            workers[self.settings.bbb_base] = self.bbb
        await monitor_workers(workers, self.unavailable_workers)

    def provider_for(self, job):
        return provider_for(job, settings=self.settings, bbb=self.bbb, workers=self.vexa_workers)

    async def process(self, job_id: str):
        await process_job(
            job_id,
            store=self.store,
            reserve_worker=self.reserve_worker,
            provider_for=self.provider_for,
            announce=self.announce,
            upload=self.upload,
            media_slots=self.media_slots,
        )

    async def upload(self, job_id: str, provider):
        await upload_recording(
            job_id,
            provider,
            settings=self.settings,
            store=self.store,
            schedule=self.schedule,
            client=self.client,
            announce=self.announce,
        )

    original_path = staticmethod(original_path)
