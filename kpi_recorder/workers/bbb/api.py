"""Private BBB worker HTTP endpoints and process lifespan."""

from __future__ import annotations

import asyncio
import hmac
import json
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse

from ...config import csv
from ...parsing import UserError, platform_for
from ...persistence.locking import process_lock
from ...runtime import supervise
from ..models import JoinRequest
from ..resources import validate_environment
from .browser import browser_context, join_url
from .recorder import Recorder


def create_app() -> FastAPI:
    token = os.getenv("BBB_WORKER_TOKEN", "")
    hosts = tuple(x.lower() for x in csv(os.getenv("BBB_ALLOWED_HOSTS", "")))
    recorder = Recorder(
        Path(os.getenv("BBB_DATA_DIR", "bbb-data")),
        hosts,
        json.loads(os.getenv("BBB_API_SECRETS_JSON") or "{}"),
    )

    @asynccontextmanager
    async def lifespan(app):
        if not token or not hosts:
            raise RuntimeError("Set BBB_WORKER_TOKEN and BBB_ALLOWED_HOSTS")
        validate_environment()
        with process_lock(recorder.folder):
            # Verify the same sandboxed browser used by jobs before reporting healthy.
            try:
                async with browser_context():
                    pass
            except Exception:
                raise RuntimeError("BBB needs a working Chromium sandbox and display") from None
            recorder.task = asyncio.create_task(
                supervise(recorder.loop, recorder.background_errors, "recordings")
            )
            try:
                yield
            finally:
                recorder.task.cancel()
                await asyncio.gather(recorder.task, return_exceptions=True)

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None)

    async def authorized(request: Request):
        if not token or not hmac.compare_digest(request.headers.get("authorization", ""), "Bearer " + token):
            raise HTTPException(401, "Unauthorized")

    @app.get("/healthz")
    def health():
        if (
            (recorder.task and recorder.task.done())
            or recorder.background_errors
            or recorder.requires_recovery()
        ):
            raise HTTPException(503, "Recorder stopped")
        return {"status": "ok"}

    @app.put("/jobs/{job_id}", dependencies=[Depends(authorized)])
    async def create(job_id: str, body: JoinRequest):
        existing = recorder.read(job_id)
        if existing:
            return {"id": job_id, "state": existing["state"]}
        if recorder.requires_recovery():
            raise HTTPException(503, "Worker state requires recovery")
        try:
            if platform_for(body.url, hosts) != "bbb":
                raise UserError("Expected a BBB URL")
            join_url(body.url, body.bot_name, body.password, recorder.secrets)
        except UserError as exc:
            raise HTTPException(422, str(exc)) from None
        if any(job["state"] in ("queued", "joining", "recording") for job in recorder.all()):
            raise HTTPException(409, "This BBB worker is busy")
        job = {"id": job_id, "state": "queued", "request": body.model_dump()}
        recorder.save(job)
        return {"id": job_id, "state": "queued"}

    @app.get("/jobs/{job_id}", dependencies=[Depends(authorized)])
    def status(job_id: str):
        job = recorder.read(job_id)
        if not job:
            raise HTTPException(404, "Unknown job")
        return {key: value for key, value in job.items() if key != "request"}

    @app.post("/jobs/{job_id}/stop", dependencies=[Depends(authorized)])
    async def stop(job_id: str):
        if not recorder.request_stop(job_id):
            raise HTTPException(404, "Unknown job")
        return {"ok": True}

    @app.get("/jobs/{job_id}/media", dependencies=[Depends(authorized)])
    def media(job_id: str):
        job = recorder.read(job_id)
        if not job or job["state"] != "done" or not (recorder.path(job_id) / "recording.mkv").exists():
            raise HTTPException(404, "Media not ready")
        return FileResponse(recorder.path(job_id) / "recording.mkv", media_type="video/x-matroska")

    @app.delete("/jobs/{job_id}/media", dependencies=[Depends(authorized)])
    def delete_media(job_id: str):
        job = recorder.read(job_id)
        if not job or job["state"] != "done":
            raise HTTPException(409, "Recording is not complete")
        (recorder.path(job_id) / "recording.mkv").unlink(missing_ok=True)
        return {"ok": True}

    return app
