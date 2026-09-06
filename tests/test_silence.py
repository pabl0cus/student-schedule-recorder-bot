import asyncio
import shutil

import pytest

from kpi_recorder.silence import SILENCE_FILTER, AudioSilence


def test_unknown_audio_and_start_end_events():
    monitor = AudioSilence()
    assert monitor.silent_since is None
    monitor.feed(b"unrelated ffmpeg output", 1)
    assert monitor.silent_since is None
    monitor.feed(b"[silencedetect @ 0x123] silence_start: 0", 2)
    assert monitor.silent_since == 2
    monitor.feed(b"[silencedetect @ 0x123] silence_end: 10 | silence_duration: 10", 10)
    assert monitor.silent_since is None
    monitor.feed(b"[silencedetect @ 0x123] silence_start: 11", 12)
    assert monitor.silent_since == 12


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="FFmpeg integration runs in Docker")
async def test_real_recorded_audio_detects_silence_sound_silence_and_eof():
    observed = []

    class ObservedSilence(AudioSilence):
        def feed(self, line, now):
            previous = self.silent_since
            super().feed(line, now)
            if self.silent_since != previous:
                observed.append(self.silent_since is not None)

    process = await asyncio.create_subprocess_exec(
        "ffmpeg",
        "-nostdin",
        "-nostats",
        "-v",
        "info",
        "-f",
        "lavfi",
        "-i",
        r"aevalsrc=if(between(t\,2\,2.5)\,0.1*sin(2*PI*440*t)\,0):s=48000:d=4.5",
        "-af",
        SILENCE_FILTER,
        "-f",
        "null",
        "-",
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE,
    )
    monitor = ObservedSilence()
    try:
        await asyncio.wait_for(monitor.consume(process.stderr), 15)
        assert await process.wait() == 0
        assert observed[:3] == [True, False, True]
        assert monitor.silent_since is None  # EOF is unknown, not prolonged silence.
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
