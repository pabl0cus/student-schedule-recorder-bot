"""Capture the BBB display and its isolated playback sink."""

import asyncio
import os
from pathlib import Path

from ...media import recording_rates


async def capture(media: Path, max_seconds: int):
    video_bps, audio_bps = recording_rates(int(os.getenv("RECORDING_TARGET_BYTES_PER_HOUR", "100000000")))
    return await asyncio.create_subprocess_exec(
        "ffmpeg",
        "-y",
        "-v",
        "error",
        "-thread_queue_size",
        "1024",
        "-f",
        "x11grab",
        "-video_size",
        "1280x720",
        "-framerate",
        "12",
        "-i",
        os.getenv("DISPLAY", ":99") + "+0,0",
        "-thread_queue_size",
        "1024",
        "-f",
        "pulse",
        "-i",
        "kpi_record.monitor",
        "-c:v",
        "libx264",
        "-threads",
        "2",
        "-preset",
        "veryfast",
        "-crf",
        "26",
        "-maxrate",
        str(video_bps),
        "-bufsize",
        str(video_bps * 2),
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        "-b:a",
        str(audio_bps),
        "-ac",
        "1",
        "-t",
        str(max_seconds),
        str(media),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
