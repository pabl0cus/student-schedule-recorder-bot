"""One iteration of the recording job state machine."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable

from ..store import Store
from .recovery import handle_job_error


async def process_job(
    job_id: str,
    *,
    store: Store,
    reserve_worker: Callable,
    provider_for: Callable,
    announce: Callable,
    upload: Callable,
    media_slots: asyncio.Semaphore,
) -> None:
    job = store.job(job_id)
    original_state = job["state"]
    try:
        if original_state == "queued":
            if not reserve_worker(job):
                return
        provider = provider_for(job)
        if original_state == "queued":
            job["state"] = "creating"
            store.put_job(job)
            created = await provider.create(job)
            current = store.job(job_id)
            current["provider_id"] = created["id"]
            if current["state"] == "creating":
                current["state"] = "active"
            store.put_job(current)
        elif original_state == "create_unknown":
            # Recovery never creates a job: a missing ID could also mean lost worker storage.
            created = await provider.retrieve(job.get("provider_id") or job_id)
            current = store.job(job_id)
            current["provider_id"] = created["id"]
            if current["state"] == "create_unknown":
                current.update(state="active", next_attempt=0)
            store.put_job(current)
        elif original_state == "stop_requested":
            await provider.stop(job["provider_id"])
            current = store.job(job_id)
            if current["state"] == "stop_requested":
                current["state"] = "active"
                store.put_job(current)
        elif original_state == "active":
            info = await provider.retrieve(job["provider_id"])
            current = store.job(job_id)
            if current["state"] != "active":
                return
            current["recovery_failures"] = 0
            current["next_attempt"] = time.time() + 10
            if info["state"] == "done":
                current.update(state="ready", next_attempt=0)
            elif info["state"] == "failed":
                current.update(state="failed", error=info.get("error", "Не вдалося записати конференцію."))
                announce(current, "failed", current["error"])
            elif info["state"] == "recording" and current.get("provider_status") != "in_call_recording":
                current["provider_status"] = "in_call_recording"
                announce(current, "recording", "Запис конференції почався.")
            elif info["state"] in ("joining", "awaiting_admission", "needs_help"):
                announce(current, "joining", "Приєднуюся до конференції. Може знадобитися допуск викладача.")
            store.put_job(current)
        elif original_state == "ready":
            async with media_slots:
                await upload(job_id, provider)
    except Exception as exc:
        handle_job_error(job_id, original_state, exc, store=store, announce=announce)
