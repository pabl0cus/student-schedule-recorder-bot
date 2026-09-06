"""Measure the audio actually being recorded; never equate unknown audio with silence."""

import asyncio
import time

SILENCE_FILTER = "silencedetect=noise=-50dB:d=1"


class AudioSilence:
    def __init__(self):
        self.silent_since: float | None = None

    def feed(self, line: bytes, now: float):
        if b"[silencedetect " not in line:
            return
        if b"silence_end:" in line:
            self.silent_since = None
        elif b"silence_start:" in line:
            # FFmpeg confirms silence after one second. Starting at receipt is
            # conservative, and avoids depending on PulseAudio's media clock.
            self.silent_since = now

    async def consume(self, stream: asyncio.StreamReader):
        try:
            while line := await stream.readline():
                self.feed(line, time.monotonic())
        finally:
            self.silent_since = None
