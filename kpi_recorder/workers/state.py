"""Serialized state transitions shared by BBB and Vexa workers."""

from __future__ import annotations

import asyncio
import threading
import time
from pathlib import Path

from ..media import probe
from .state_files import JobFiles


class RecordingState:
    invalid_video_error = "BBB не повернув коректне відео."

    def __init__(self, folder: Path):
        self.folder = folder
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.files = JobFiles(folder)
        self._lock = threading.RLock()
        self.stops: dict[str, asyncio.Event] = {}
        self.task = None
        self.background_errors = {}
        self._maintained_at = 0

    def path(self, job_id: str) -> Path:
        return self.files.path(job_id)

    def read(self, job_id: str) -> dict | None:
        with self._lock:
            return self.files.read(job_id)

    def save(self, job: dict):
        with self._lock:
            current = self.files.read(job["id"])
            if current and (
                current.get("recovery_required")
                or (current["state"] in ("done", "failed") and job["state"] != current["state"])
            ):
                job.clear()
                job.update(current)
                return
            if current and current.get("stop_requested"):
                job["stop_requested"] = True
            self.files.write(job)

    def request_stop(self, job_id: str) -> dict | None:
        with self._lock:
            job = self.files.read(job_id)
            if not job or job["state"] in ("done", "failed"):
                return job
            job["stop_requested"] = True
            if job["state"] == "queued":
                job.update(state="failed", error="Запис скасовано до входу.", finished_at=time.time())
                job.pop("request", None)
            self.files.write(job)
            if job_id in self.stops:
                self.stops[job_id].set()
            return job

    def all(self, states=None) -> list[dict]:
        with self._lock:
            return self.files.all(states)

    def requires_recovery(self) -> bool:
        return any(job.get("recovery_required") for job in self.all(states=("failed",)))

    def maintain(self):
        now = time.time()
        if now - self._maintained_at >= 3600:
            with self._lock:
                self.files.maintain(now)
            self._maintained_at = now

    async def finish(self, job: dict, error: str | None = None):
        media = self.path(job["id"]) / "recording.mkv"
        try:
            await probe(media)
            job.update(state="done", warning=error)
        except Exception:
            job.update(state="failed", error=error or self.invalid_video_error)
        job.pop("request", None)
        job["finished_at"] = time.time()
        self.save(job)
