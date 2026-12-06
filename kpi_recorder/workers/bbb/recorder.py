"""BBB browser lifecycle, stop conditions and recording recovery."""

from __future__ import annotations

import asyncio
import logging
import time
import traceback
from pathlib import Path
from urllib.parse import urlsplit

from ...config import HARD_RECORDING_LIMIT_SECONDS
from ...parsing import UserError
from ..resources import disk_exhausted, ensure_space
from ..state import RecordingState
from .browser import ENDED_SELECTOR, browser_context, join, prepare_capture
from .capture import capture

logger = logging.getLogger(__name__)


class Recorder(RecordingState):
    def __init__(self, folder: Path, hosts: tuple[str, ...], secrets: dict):
        super().__init__(folder)
        self.hosts, self.secrets = hosts, secrets
        self.join_progress = {}

    async def join(self, page, request: dict, stop: asyncio.Event):
        await join(page, request, stop, secrets=self.secrets, progress=self.join_progress)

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
        self.join_progress = {"stage": "launch_browser"}
        try:
            ensure_space(self.folder, request["max_seconds"])
            async with browser_context() as context:
                try:
                    page = context.pages[0] if context.pages else await context.new_page()

                    async def guard(route):
                        if route.request.is_navigation_request():
                            dest = urlsplit(route.request.url)
                            if (
                                dest.scheme != "https"
                                or dest.hostname not in self.hosts
                                or dest.port not in (None, 443)
                                or dest.username
                                or dest.password
                            ):
                                self.join_progress["blocked_navigation"] = True
                                await route.abort()
                                return
                        await route.continue_()

                    await context.route("**/*", guard)
                    await self.join(page, request, stop)
                    if stop.is_set():
                        raise UserError("BBB: підключення скасовано.")
                    self.join_progress["stage"] = "prepare_capture"
                    await prepare_capture(page)
                    if stop.is_set():
                        raise UserError("BBB: підключення скасовано.")
                    media = self.path(job["id"]) / "recording.mkv"
                    self.join_progress["stage"] = "capture"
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
        except asyncio.CancelledError:
            warning = "BBB worker зупинено; збережено доступну частину запису."
            raise
        except UserError as exc:
            warning = str(exc)
        except Exception as exc:
            stage = self.join_progress.get("stage", "unknown")
            # Playwright exception text/locals can contain signed URLs and passwords.
            # Log only a fixed stage, exception class and source locations.
            frames = " > ".join(
                f"{Path(frame.filename).name}:{frame.lineno}:{frame.name}"
                for frame in traceback.extract_tb(exc.__traceback__)[-6:]
            )
            logger.error(
                "BBB job=%s stage=%s exception=%s frames=%s", job["id"], stage, type(exc).__name__, frames
            )
            job["failure_stage"] = stage
            if self.join_progress.get("blocked_navigation"):
                warning = "BBB перенаправив бота на недозволену адресу. Адміністратор має перевірити маршрут."
            elif stage == "launch_browser":
                warning = "BBB: не вдалося запустити Chromium. Адміністратор має перевірити пісочницю."
            elif stage in ("open_audio", "connect_audio"):
                warning = "BBB: не вдалося підключити аудіо. Спробуй ще раз; причину збережено для перевірки."
            else:
                warning = "BBB: збій підключення або запису. Спробуй ще раз; причину збережено для перевірки."
        finally:
            try:
                await self.finish(job, warning)
            finally:
                self.stops.pop(job["id"], None)
