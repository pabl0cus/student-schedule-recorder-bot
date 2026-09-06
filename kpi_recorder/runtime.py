"""Restart failed background loops while keeping shutdown and health truthful."""

import asyncio
import logging
from collections.abc import Awaitable, Callable

logger = logging.getLogger(__name__)


async def supervise(
    operation: Callable[[], Awaitable],
    errors: dict,
    name: str,
    *,
    retry_seconds=5,
    stable_seconds=5,
):
    while True:
        task = asyncio.create_task(operation(), name=name)
        try:
            try:
                await asyncio.wait_for(asyncio.shield(task), stable_seconds)
            except TimeoutError:
                errors.pop(name, None)
                await task
            raise RuntimeError("Background loop returned")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            errors[name] = type(exc).__name__
            logger.error("Background loop %s failed: %s; restarting", name, type(exc).__name__)
        finally:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        await asyncio.sleep(retry_seconds)
