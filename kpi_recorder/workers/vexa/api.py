"""Private Vexa worker HTTP endpoints and process lifespan."""

from __future__ import annotations

import asyncio
import hmac
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse

from ...integrations.errors import RemoteError
from ...media import run_process
from ...parsing import UserError, platform_for, with_password
from ...persistence.locking import process_lock
from ...runtime import supervise
from ..models import JoinRequest
from ..resources import validate_environment
from .client import VexaAPI, provision_key
from .constants import PENDING
from .recorder import VexaRecorder


def create_app():
    token = os.environ.get("VEXA_WORKER_TOKEN", "")
    folder = Path(os.getenv("VEXA_DATA_DIR", "/recordings"))
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)

    @asynccontextmanager
    async def lifespan(app):
        if not token:
            raise RuntimeError("VEXA_WORKER_TOKEN is required")
        validate_environment()
        with process_lock(folder):
            logging.getLogger("httpx").setLevel(logging.WARNING)
            async with httpx.AsyncClient() as client:
                if os.getenv("MINIO_ENDPOINT"):
                    await run_process(
                        "/opt/venvs/meeting/bin/python",
                        "/opt/kpi-recorder/deploy/init_vexa_storage.py",
                        timeout=60,
                    )
                key = await provision_key(client, folder)
                api = VexaAPI(client, key)
                app.state.recorder = recorder = VexaRecorder(folder, api)
                recorder.task = asyncio.create_task(
                    supervise(recorder.loop, recorder.background_errors, "recordings")
                )
                try:
                    yield
                finally:
                    recorder.task.cancel()
                    await asyncio.gather(recorder.task, return_exceptions=True)

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None)

    def authorized(request: Request):
        if not token or not hmac.compare_digest(request.headers.get("authorization", ""), "Bearer " + token):
            raise HTTPException(401, "Unauthorized")

    @app.get("/healthz")
    async def health():
        recorder = app.state.recorder
        if recorder.task.done() or recorder.background_errors or recorder.requires_recovery():
            raise HTTPException(503, "Recorder stopped")
        try:
            await recorder.api.request("GET", "/meetings", params={"limit": 1})
        except RemoteError:
            raise HTTPException(503, "Vexa unavailable") from None
        return {"status": "ok", "provider": "vexa", "capacity": 1}

    @app.put("/jobs/{job_id}", dependencies=[Depends(authorized)])
    async def create(job_id: str, body: JoinRequest):
        recorder = app.state.recorder
        existing = recorder.read(job_id)
        if existing:
            return {"id": job_id, "state": existing["state"]}
        if recorder.requires_recovery():
            raise HTTPException(503, "Worker state requires recovery")
        try:
            platform = platform_for(body.url)
            with_password({**body.model_dump(), "platform": platform})
        except UserError as exc:
            raise HTTPException(422, str(exc)) from None
        if any(job["state"] in PENDING for job in recorder.all()):
            raise HTTPException(409, "This Vexa worker is busy")
        job = {"id": job_id, "state": "queued", "request": body.model_dump()}
        recorder.save(job)
        return {"id": job_id, "state": "queued"}

    @app.get("/jobs/{job_id}", dependencies=[Depends(authorized)])
    def status(job_id: str):
        job = app.state.recorder.read(job_id)
        if not job:
            raise HTTPException(404, "Unknown job")
        return {
            key: job[key]
            for key in ("id", "state", "error", "warning", "participant_count", "stop_reason")
            if key in job
        }

    @app.post("/jobs/{job_id}/stop", dependencies=[Depends(authorized)])
    async def stop(job_id: str):
        recorder = app.state.recorder
        if not recorder.request_stop(job_id):
            raise HTTPException(404, "Unknown job")
        return {"ok": True}

    @app.get("/jobs/{job_id}/media", dependencies=[Depends(authorized)])
    def media(job_id: str):
        recorder = app.state.recorder
        job = recorder.read(job_id)
        path = recorder.path(job_id) / "recording.mkv"
        if not job or job["state"] != "done" or not path.exists():
            raise HTTPException(404, "Media not ready")
        return FileResponse(path, media_type="video/x-matroska")

    @app.delete("/jobs/{job_id}/media", dependencies=[Depends(authorized)])
    def delete_media(job_id: str):
        recorder = app.state.recorder
        job = recorder.read(job_id)
        if not job or job["state"] != "done":
            raise HTTPException(409, "Recording is not complete")
        (recorder.path(job_id) / "recording.mkv").unlink(missing_ok=True)
        return {"ok": True}

    return app
