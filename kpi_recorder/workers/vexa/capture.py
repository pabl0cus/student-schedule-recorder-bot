"""Capture Vexa playback and fullscreen video with the existing encoder settings."""

import asyncio
import os
from pathlib import Path

from ...media import recording_rates, run_process
from ...silence import SILENCE_FILTER


async def capture(media: Path, max_seconds: int):
    # Separate playback from Vexa's muted TTS/microphone loopback graph.
    await run_process("pactl", "set-default-sink", "kpi_playback", timeout=10)
    await run_process(
        "xdotool", "getactivewindow", "windowsize", "1920", "1080", "windowmove", "0", "0", timeout=10
    )
    video_bps, audio_bps = recording_rates(int(os.getenv("RECORDING_TARGET_BYTES_PER_HOUR", "100000000")))
    return await asyncio.create_subprocess_exec(
        "ffmpeg",
        "-y",
        "-nostats",
        "-v",
        "info",
        "-thread_queue_size",
        "1024",
        "-f",
        "x11grab",
        "-video_size",
        "1920x1080",
        "-framerate",
        "12",
        "-i",
        os.getenv("DISPLAY", ":99") + "+0,0",
        "-thread_queue_size",
        "1024",
        "-f",
        "pulse",
        "-i",
        "kpi_playback.monitor",
        "-af",
        SILENCE_FILTER,
        "-vf",
        "scale=1280:720",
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
        stderr=asyncio.subprocess.PIPE,
    )
