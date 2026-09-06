"""Avoid assigning new recordings to unhealthy workers; existing ownership never changes."""

import asyncio


async def monitor_workers(workers: dict, unavailable: set):
    async def available(url, worker):
        try:
            await worker.request("GET", "/healthz", timeout=10)
            return url, True
        except Exception:
            return url, False

    while True:
        status = await asyncio.gather(*(available(url, worker) for url, worker in workers.items()))
        unavailable.clear()
        unavailable.update(url for url, ok in status if not ok)
        await asyncio.sleep(15)
