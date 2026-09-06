"""Offline Vexa browser/Pulse/FFmpeg smoke + real local Vexa API planning contract.

Run before enabling Telegram polling. No public conference is joined; no site upload.
"""

import array
import asyncio
import json
import math
import os
import re
import tempfile
import time
import uuid
from pathlib import Path

import httpx

from kpi_recorder.media import prepare, probe
from kpi_recorder.vexa_worker import VexaAPI, VexaRecorder


async def main():
    async with httpx.AsyncClient() as client:
        api = VexaAPI(client, Path("/recordings/vexa-api.key").read_text().strip())
        assert not (await api.request("GET", "/bots/status"))["running"]
        planned = await api.request(
            "POST",
            "/meetings",
            json={
                "title": "offline-contract-" + uuid.uuid4().hex,
                "meeting_url": "https://meet.google.com/abc-defg-hij",
                "auto_join": False,
            },
        )
        assert planned["status"] == "idle" and planned["native_meeting_id"] == "abc-defg-hij"
        detail = await api.request("GET", f"/meetings/{planned['id']}")
        assert detail["id"] == planned["id"]
        await api.stop(detail)
        print("Real local Vexa API: plan -> read -> delete passed; no bot spawned.")
    with tempfile.TemporaryDirectory(prefix="kpi-vexa-smoke-") as temporary:
        folder = Path(temporary)
        browser = await asyncio.create_subprocess_exec(
            "node",
            "--require=/opt/kpi-recorder/deploy/vexa-kiosk.cjs",
            "/tmp/smoke_vexa_browser.js",
            env={**os.environ, "KPI_SMOKE_BROWSER_DIR": str(folder / "browser")},
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
        )
        try:
            while True:
                line = await asyncio.wait_for(browser.stdout.readline(), 40)
                if line.strip() == b"READY":
                    break
                if not line:
                    raise RuntimeError("Browser exited before READY")
            started = None
            meeting = {"id": 42, "platform": "zoom", "native_meeting_id": "123456789", "status": "idle"}

            def handle(request):
                nonlocal started
                if request.method == "POST":
                    if request.url.path == "/bots":
                        started = time.monotonic()
                    return httpx.Response(201, json=meeting)
                state = (
                    "idle"
                    if started is None
                    else (
                        "active"
                        if time.monotonic() - started < int(os.getenv("KPI_SMOKE_SECONDS", "7"))
                        else "completed"
                    )
                )
                return httpx.Response(200, json={**meeting, "status": state})

            async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
                recorder = VexaRecorder(folder / "jobs", VexaAPI(client, "offline"))
                job = {
                    "id": "e" * 32,
                    "state": "queued",
                    "request": {
                        "url": "https://zoom.us/j/123456789",
                        "password": "test",
                        "bot_name": "КПІ Запис пар бот",
                        "max_seconds": 30,
                    },
                }
                recorder.save(job)
                await asyncio.wait_for(recorder.record(job), 45)
                assert recorder.read(job["id"])["state"] == "done", recorder.read(job["id"])["state"]
                source = recorder.path(job["id"]) / "recording.mkv"
                target = await prepare(source, folder / "upload.mp4", 8 * 1024**2)
                duration = await probe(target)
                assert duration > 4
                proc = await asyncio.create_subprocess_exec(
                    "ffmpeg",
                    "-hide_banner",
                    "-i",
                    str(target),
                    "-af",
                    "volumedetect",
                    "-vn",
                    "-f",
                    "null",
                    "-",
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.PIPE,
                )
                _, stderr = await proc.communicate()
                mean = float(re.search(rb"mean_volume: ([-\d.]+) dB", stderr).group(1))
                assert mean > -45, f"Audio is silent: {mean}"
                frequency = int(os.getenv("KPI_SMOKE_FREQUENCY", "440"))
                frequencies = tuple(
                    int(f) for f in os.getenv("KPI_SMOKE_FREQUENCIES", "440,880,1320").split(",")
                )
                proc = await asyncio.create_subprocess_exec(
                    "ffmpeg",
                    "-v",
                    "error",
                    "-ss",
                    "1",
                    "-i",
                    str(target),
                    "-t",
                    "2",
                    "-f",
                    "s16le",
                    "-ac",
                    "1",
                    "-ar",
                    "8000",
                    "-",
                    stdout=asyncio.subprocess.PIPE,
                )
                raw, _ = await proc.communicate()
                samples = array.array("h", raw)
                energies = {
                    f: abs(
                        sum(
                            s
                            * complex(
                                math.cos(2 * math.pi * f * i / 8000), math.sin(2 * math.pi * f * i / 8000)
                            )
                            for i, s in enumerate(samples)
                        )
                    )
                    for f in frequencies
                }
                assert max(energies, key=energies.get) == frequency, energies
                other = max(v for f, v in energies.items() if f != frequency)
                isolation = energies[frequency] / max(other, 1)
                assert isolation > 100, f"Other worker audio leaked: {isolation}"
                proc = await asyncio.create_subprocess_exec(
                    "ffmpeg",
                    "-v",
                    "error",
                    "-ss",
                    "2",
                    "-i",
                    str(target),
                    "-frames:v",
                    "1",
                    "-vf",
                    "crop=10:10:400:300,scale=1:1",
                    "-f",
                    "rawvideo",
                    "-pix_fmt",
                    "rgb24",
                    "-",
                    stdout=asyncio.subprocess.PIPE,
                )
                pixel, _ = await proc.communicate()
                expected = os.getenv("KPI_SMOKE_COLOR", "#ff0000")
                expected_rgb = bytes.fromhex(expected.lstrip("#"))
                assert len(pixel) == 3 and all(
                    abs(a - b) < 40 for a, b in zip(pixel, expected_rgb, strict=True)
                ), list(pixel)
                print(
                    json.dumps(
                        {
                            "capture": "passed",
                            "seconds": round(duration, 2),
                            "bytes": target.stat().st_size,
                            "mb_per_hour": round(target.stat().st_size / duration * 3600 / 1_000_000, 2),
                            "mean_audio_db": mean,
                            "frequency_hz": frequency,
                            "audio_isolation_ratio": round(isolation),
                            "pixel_rgb": list(pixel),
                            "overlap_start": job["recording_started"],
                            "overlap_end": job["finished_at"],
                        }
                    )
                )
        finally:
            if browser.returncode is None:
                browser.stdin.write(b"quit\n")
                try:
                    await asyncio.wait_for(browser.wait(), 10)
                except TimeoutError:
                    browser.kill()
                    await browser.wait()
                assert browser.returncode == 0, "Browser fullscreen check failed"


if __name__ == "__main__":
    asyncio.run(main())
