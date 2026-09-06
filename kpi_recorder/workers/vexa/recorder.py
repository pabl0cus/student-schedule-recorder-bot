"""Vexa job recovery and plan ownership, independent of the BBB browser."""

from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path

from ...integrations.errors import RemoteError
from ..state import RecordingState
from .capture import capture
from .client import VexaAPI
from .constants import PENDING
from .session import record

logger = logging.getLogger("kpi_recorder.vexa_worker")


class VexaRecorder(RecordingState):
    invalid_video_error = "Vexa не повернула відео. Перевір допуск у конференцію."

    def __init__(self, folder: Path, api: VexaAPI):
        super().__init__(folder)
        self.api = api

    async def loop(self):
        # Restarting the capture service interrupts video. Stop its old Vexa process,
        # preserve the partial MKV, and release the display only after confirmed leave.
        for job in self.all(states=PENDING):
            if job["state"] in PENDING - {"queued"}:
                job.update(stop_requested=True, warning="Сервіс перезапустився; збережено частину запису.")
                self.save(job)
        while True:
            for job in self.all(states=PENDING):
                if job["state"] in PENDING and not self.requires_recovery():
                    try:
                        await self.record(job)
                    except Exception as exc:
                        logger.warning("Vexa job %s: %s", job["id"], type(exc).__name__)
                        await asyncio.sleep(10)
            self.maintain()
            await asyncio.sleep(1)

    async def plan(self, job):
        if job.get("meeting_id"):
            return
        if job.get("plan_sent"):
            meeting = await self.api.find_plan(job["id"])
            if not meeting:
                # A lost plan response cannot have launched a bot. Never resend the POST.
                if time.time() - job["plan_sent"] > 90:
                    await self.finish(job, "Не вдалося створити завдання Vexa. Надішли код пари повторно.")
                    return
                raise RemoteError("Vexa")
        else:
            job.update(state="joining", plan_sent=time.time())
            self.save(job)
            meeting = await self.api.request(
                "POST",
                "/meetings",
                json={
                    "title": "kpi-job-" + job["id"],
                    "meeting_url": job["request"]["url"],
                    "auto_join": False,
                },
            )
        job["meeting_id"] = meeting["id"]
        self.save(job)

    async def capture(self, job):
        return await capture(self.path(job["id"]) / "recording.mkv", job["request"]["max_seconds"])

    async def record(self, job):
        current = self.read(job["id"])
        if current and current["state"] in PENDING:
            job.update(current)
            await record(self, job)
