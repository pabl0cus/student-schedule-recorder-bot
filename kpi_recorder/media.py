from __future__ import annotations

import asyncio
import json
import math
import os
import shutil
from pathlib import Path

import httpx

from .config import Settings
from .parsing import UserError


async def download(settings: Settings, source: dict, target: Path, client: httpx.AsyncClient):
    url = source["url"]
    worker = source.get("worker") or ("bbb" if source.get("bbb") else "")
    if worker not in ("bbb", "vexa"):
        raise UserError("Невідоме джерело відео.")
    bases = settings.vexa_urls if worker == "vexa" else (settings.bbb_base,)
    token = getattr(settings, worker + "_token")
    headers = {"Authorization": "Bearer " + token}
    partial = target.with_suffix(".part")
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    total = 0
    try:
        if not any(base and url.startswith(base + "/jobs/") for base in bases):
            raise UserError("Некоректна адреса відео worker.")
        async with client.stream(
            "GET", url, headers=headers, timeout=120, follow_redirects=False
        ) as response:
            if response.is_redirect:
                raise UserError("Worker не повинен перенаправляти завантаження.")
            response.raise_for_status()
            expected = int(response.headers.get("content-length", 0))
            if expected > settings.max_download_bytes:
                raise UserError("Оригінал відео перевищує ліміт завантаження бота.")
            if shutil.disk_usage(target.parent).free < max(expected * 2, 1024**3):
                raise UserError("На сервері недостатньо місця для відео.")
            with partial.open("wb") as output:
                async for chunk in response.aiter_bytes(1024 * 1024):
                    total += len(chunk)
                    if total > settings.max_download_bytes:
                        raise UserError("Оригінал відео перевищує ліміт завантаження бота.")
                    await asyncio.to_thread(output.write, chunk)
                output.flush()
                os.fsync(output.fileno())
            if not total or (expected and total != expected):
                raise UserError("Відео завантажилося не повністю.")
            partial.replace(target)
            return
    finally:
        partial.unlink(missing_ok=True)


async def run_process(*args: str, timeout: int = 1800) -> bytes:
    process = await asyncio.create_subprocess_exec(
        *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        stdout, _ = await asyncio.wait_for(process.communicate(), timeout)
        if process.returncode:
            raise UserError("FFmpeg не зміг обробити відео. Оригінал збережено для повторної спроби.")
        return stdout
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()


async def probe(path: Path) -> float:
    raw = await run_process(
        "ffprobe",
        "-v",
        "error",
        "-show_entries",
        "format=duration:stream=codec_type",
        "-of",
        "json",
        str(path),
        timeout=60,
    )
    result = json.loads(raw)
    duration = float(result["format"]["duration"])
    if (
        not math.isfinite(duration)
        or duration <= 0
        or not any(s["codec_type"] == "video" for s in result.get("streams", []))
    ):
        raise UserError("Запис не містить коректного відео.")
    return duration


def recording_rates(bytes_per_hour: int) -> tuple[int, int]:
    """Leave 10% for container overhead and encoder bursts; AAC mono is for speech."""
    audio_bps = 48_000
    video_bps = int(bytes_per_hour * 8 / 3600 * 0.90) - audio_bps
    if video_bps < 32_000:
        raise UserError("Ліміт розміру замалий для відео зі звуком.")
    return video_bps, audio_bps


async def prepare(source: Path, target: Path, max_bytes: int) -> Path:
    duration = await probe(source)
    if source.suffix == ".mp4" and source.stat().st_size <= max_bytes:
        return source
    if target.exists():
        if target.stat().st_size <= max_bytes:
            await probe(target)
            return target
        target.unlink()
    bitrate = int(max_bytes * 8 * 0.92 / duration) - 64_000
    if bitrate < 80_000:
        raise UserError("Відео надто довге для ліміту сайту. Потрібно збільшити ліміт або розділити запис.")
    partial = target.with_name(target.stem + ".partial.mp4")
    try:
        # Keep the capture bitrate, resolution and frame rate. Only the existing
        # absolute site limit can require a transcode.
        try:
            await run_process(
                "ffmpeg",
                "-nostdin",
                "-y",
                "-v",
                "error",
                "-i",
                str(source),
                "-map",
                "0:v:0",
                "-map",
                "0:a:0?",
                "-c",
                "copy",
                "-movflags",
                "+faststart",
                str(partial),
            )
            await probe(partial)
            if partial.stat().st_size <= max_bytes:
                partial.replace(target)
                return target
        except UserError:
            pass
        await run_process(
            "ffmpeg",
            "-nostdin",
            "-y",
            "-v",
            "error",
            "-i",
            str(source),
            "-map",
            "0:v:0",
            "-map",
            "0:a:0?",
            "-c:v",
            "libx264",
            "-threads",
            "2",
            "-preset",
            "fast",
            "-pix_fmt",
            "yuv420p",
            "-b:v",
            str(bitrate),
            "-maxrate",
            str(bitrate),
            "-bufsize",
            str(bitrate * 2),
            "-c:a",
            "aac",
            "-b:a",
            "64000",
            "-ac",
            "2",
            "-movflags",
            "+faststart",
            str(partial),
            timeout=max(1800, int(duration * 3)),
        )
        if partial.stat().st_size > max_bytes:
            raise UserError("Після стиснення відео перевищує ліміт сайту. Оригінал збережено.")
        await probe(partial)
        partial.replace(target)
        return target
    finally:
        partial.unlink(missing_ok=True)
