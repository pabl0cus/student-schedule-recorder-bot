"""Atomic JSON files, cached reads and quarantine without forgetting job identity."""

import copy
import json
import logging
import os
import re
import tempfile
import time
import uuid
from pathlib import Path

from fastapi import HTTPException

logger = logging.getLogger(__name__)
STATES = {"queued", "joining", "recording", "finishing", "done", "failed"}


class JobFiles:
    def __init__(self, folder: Path):
        self.folder = folder
        self.cache = {}

    def path(self, job_id: str) -> Path:
        if not re.fullmatch(r"[a-f0-9]{32}", job_id):
            raise HTTPException(422, "Invalid job ID")
        archived = self.folder / "archive" / job_id
        return archived if archived.exists() else self.folder / job_id

    def write(self, job: dict):
        folder = self.path(job["id"])
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", dir=folder, prefix=".job-", delete=False) as output:
                temporary = Path(output.name)
                json.dump(job, output, ensure_ascii=False)
                output.flush()
                os.fsync(output.fileno())
            temporary.replace(folder / "job.json")
            descriptor = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
            self.cache.pop(job["id"], None)
        finally:
            if temporary:
                temporary.unlink(missing_ok=True)

    def read(self, job_id: str) -> dict | None:
        path = self.path(job_id) / "job.json"
        try:
            stat = path.stat()
        except FileNotFoundError:
            return None
        fingerprint = (stat.st_mtime_ns, stat.st_size, stat.st_ino)
        cached = self.cache.get(job_id)
        if cached and cached[0] == fingerprint:
            return copy.deepcopy(cached[1])
        try:
            job = json.loads(path.read_text())
            if not isinstance(job, dict) or job.get("id") != job_id or job.get("state") not in STATES:
                raise ValueError
            if job["state"] not in ("done", "failed"):
                request = job.get("request")
                if not isinstance(request, dict) or not all(
                    k in request for k in ("url", "bot_name", "max_seconds")
                ):
                    raise ValueError
        except (ValueError, UnicodeError):
            # Keep evidence and a tombstone. Returning None could allow a duplicate join.
            path.replace(path.with_name(f"job.corrupt-{uuid.uuid4().hex}.json"))
            job = {
                "id": job_id,
                "state": "failed",
                "recovery_required": True,
                "finished_at": time.time(),
                "error": "Пошкоджено стан запису. Worker очікує перевірки адміністратором.",
            }
            self.write(job)
            logger.error("Worker job %s quarantined; new joins are blocked until recovery", job_id)
            return job
        self.cache[job_id] = (fingerprint, copy.deepcopy(job))
        return job

    def all(self, states=None) -> list[dict]:
        result = []
        for path in sorted(self.folder.glob("*/job.json")):
            if not re.fullmatch(r"[a-f0-9]{32}", path.parent.name):
                continue
            job = self.read(path.parent.name)
            if job and (states is None or job["state"] in states):
                result.append(job)
        return result

    def maintain(self, now: float):
        for job in self.all(states=("done", "failed")):
            if job.get("recovery_required"):
                continue
            age = now - job.get("finished_at", now)
            folder = self.path(job["id"])
            if job["state"] == "done" and age > 7 * 86400:
                (folder / "recording.mkv").unlink(missing_ok=True)
            if age > 90 * 86400 and folder.parent == self.folder:
                archive = self.folder / "archive"
                archive.mkdir(exist_ok=True, mode=0o700)
                folder.rename(archive / job["id"])
                self.cache.pop(job["id"], None)
