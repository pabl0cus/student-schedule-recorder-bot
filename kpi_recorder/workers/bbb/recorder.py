"""BBB browser lifecycle, stop conditions and recording recovery."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from urllib.parse import urlsplit

from ...config import HARD_RECORDING_LIMIT_SECONDS
from ...parsing import UserError
from ..resources import disk_exhausted, ensure_space
from ..state import RecordingState
from .browser import ENDED_SELECTOR, join
from .capture import capture


class Recorder(RecordingState):
    def __init__(self, folder: Path, hosts: tuple[str, ...], secrets: dict):
        super().__init__(folder)
        self.hosts, self.secrets = hosts, secrets

    async def join(self, page, request: dict, stop: asyncio.Event):
        await join(page, request, stop, secrets=self.secrets)

    async def loop(self):
        # A restart must never rejoin an already started conference and create a duplicate.
        for job in self.all(states=("queued", "joining", "recording")):
            if job["state"] in ("joining", "recording"):
                await self.finish(job, "BBB worker перезапустився; збережено доступну частину запису.")
        while True:
            for job in self.all(states=("queued", "joining", "recording")):
                if job["state"] == "queued" and not self.requires_recovery():
                    await self.record(job)
            self.maintain()
            await asyncio.sleep(1)

    async def record(self, job: dict):
        from playwright.async_api import async_playwright

        current = self.read(job["id"])
        if not current or current["state"] != "queued":
            return
        job.update(current)
        stop = self.stops.setdefault(job["id"], asyncio.Event())
        request = job["request"]
        request["max_seconds"] = min(request["max_seconds"], HARD_RECORDING_LIMIT_SECONDS)
        job["state"] = "joining"
        self.save(job)
        process = None
        warning = None
        try:
            ensure_space(self.folder, request["max_seconds"])
            async with async_playwright() as playwright:
                browser = await playwright.chromium.launch(
                    headless=False,
                    args=[
                        "--no-sandbox",
                        "--autoplay-policy=no-user-gesture-required",
                        "--kiosk",
                        "--window-size=1280,720",
                    ],
                )
                try:
                    context = await browser.new_context(
                        viewport={"width": 1280, "height": 720}, locale="en-US"
                    )
                    page = await context.new_page()

                    async def guard(route):
                        if route.request.is_navigation_request() and route.request.frame == page.main_frame:
                            dest = urlsplit(route.request.url)
                            if dest.scheme != "https" or dest.hostname not in self.hosts:
                                await route.abort()
                                return
                        await route.continue_()

                    await page.route("**/*", guard)
                    await self.join(page, request, stop)
                    media = self.path(job["id"]) / "recording.mkv"
                    process = await capture(media, request["max_seconds"])
                    job["state"] = "recording"
                    self.save(job)
                    deadline = time.monotonic() + request["max_seconds"]
                    alone_since = None
                    while time.monotonic() < deadline and not stop.is_set() and process.returncode is None:
                        if disk_exhausted(self.folder):
                            warning = "На сервері закінчується місце. Збережено доступну частину запису."
                            break
                        if page.is_closed() or await page.locator(ENDED_SELECTOR).first.is_visible():
                            break
                        users = await page.locator('[data-test="userListItem"]').count()
                        # Only use a visible user list; hidden/unmounted UI must not imply an empty meeting.
                        if (
                            await page.locator('[data-test="userListContent"]').first.is_visible()
                            and users == 0
                        ):
                            alone_since = alone_since or time.monotonic()
                            if time.monotonic() - alone_since > 120:
                                break
                        else:
                            alone_since = None
                        if media.exists() and media.stat().st_size > 4 * 1024**3:
                            warning = "Досягнуто ліміту розміру запису BBB."
                            break
                        await asyncio.sleep(1)
                finally:
                    if process and process.returncode is None:
                        try:
                            process.stdin.write(b"q\n")
                            await process.stdin.drain()
                            await asyncio.wait_for(process.wait(), 30)
                        except (TimeoutError, BrokenPipeError, ConnectionResetError):
                            process.kill()
                            await process.wait()
                    await browser.close()
        except asyncio.CancelledError:
            warning = "BBB worker зупинено; збережено доступну частину запису."
            raise
        except UserError as exc:
            warning = str(exc)
        except Exception:
            warning = "Помилка браузерного запису BBB. Перевір гостьовий доступ і селектори цієї версії BBB."
        finally:
            await self.finish(job, warning)
            self.stops.pop(job["id"], None)
