"""Assign workers durably before any network await; preserve original job ownership."""

from __future__ import annotations

import time
from collections.abc import Callable

from ..config import Settings
from ..integrations.workers import Worker
from ..parsing import UserError
from ..store import Store


def reserve_worker(
    job: dict, *, settings: Settings, store: Store, announce: Callable, unavailable=()
) -> bool:
    """Assign durably before the first network await; one event loop owns the store."""
    provider = job["provider"]
    default = settings.bbb_base if provider == "bbb" else settings.vexa_base
    urls = (settings.bbb_base,) if provider == "bbb" else settings.vexa_urls
    busy = {
        j.get("worker_url", default)
        for j in store.jobs(
            states=("creating", "create_unknown", "active", "stop_requested", "stopping", "needs_review"),
        )
        if j["provider"] == provider and j["id"] != job["id"]
    }
    if not job.get("worker_url"):
        available = next((url for url in urls if url and url not in busy and url not in unavailable), None)
        if not available:
            job["next_attempt"] = time.time() + 10
            store.put_job(job)
            announce(job, "waiting_worker", "Усі місця запису зайняті. Очікую вільне місце.")
            return False
        job["worker_url"] = available
    job["state"] = "creating"
    store.put_job(job)
    return True


def provider_for(job: dict, *, settings: Settings, bbb: Worker, workers: dict[str, Worker]) -> Worker:
    if job["provider"] == "bbb":
        return bbb
    # Legacy jobs remain on their original worker, including pending uploads.
    url = job.get("worker_url", settings.vexa_base)
    if url not in workers:
        raise UserError("Worker цього запису відсутній у конфігурації. Потрібне відновлення його адреси.")
    return workers[url]
