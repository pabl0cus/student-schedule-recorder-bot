"""Offline Chromium/Xvfb/PulseAudio/FFmpeg smoke test using a synthetic BBB page.

Run inside the BBB image with the same audio/display setup as the real worker.
It never joins an external meeting or uploads media.
"""

import asyncio
import json
import os
import re
import tempfile
from pathlib import Path

from kpi_recorder.bbb_worker import Recorder
from kpi_recorder.media import probe

PAGE = """<!doctype html><html><body style="background:#20354a;color:white;font-size:38px">
<form onsubmit="event.preventDefault(); join()">
  <input name="name"><input name="access_code"><button type="submit">Join</button>
  <input type="checkbox" name="CONSENT_NAME" required>
</form><script>
function join() {
  if(document.querySelector('[name=name]').value !== 'КПІ Запис пар бот') throw Error('name');
  if(document.querySelector('[name=access_code]').value !== '12345') throw Error('password');
  if(!document.querySelector('input[type=checkbox]').checked) throw Error('recording consent');
  document.body.innerHTML='<h1>KPI recording test</h1><button data-test="listenOnlyBtn">Listen only</button>';
  document.querySelector('button').onclick = () => {
    const audio = new AudioContext(); const oscillator = audio.createOscillator();
    oscillator.frequency.value=440; oscillator.connect(audio.destination); oscillator.start();
    document.querySelector('button').outerHTML='<button data-test="leaveListenOnly">Leave audio</button>';
    setTimeout(() => {
      document.body.insertAdjacentHTML('beforeend', '<div data-test="meetingEndedModal">Meeting ended</div>');
    }, 6500);
  };
}
</script></body></html>"""


class SyntheticRecorder(Recorder):
    async def join(self, page, request, stop):
        await page.route(
            "https://bbb.example.edu/**",
            lambda route: route.fulfill(
                status=200,
                content_type="text/html; charset=utf-8",
                body=PAGE.replace("CONSENT_NAME", os.getenv("BBB_SMOKE_CONSENT_NAME", "consent")),
            ),
        )
        try:
            await asyncio.wait_for(super().join(page, request, stop), 20)
        except TimeoutError:
            print("Synthetic page after join timeout:", await page.locator("body").inner_text(), flush=True)
            raise


async def main():
    with tempfile.TemporaryDirectory() as folder:
        recorder = SyntheticRecorder(Path(folder), ("bbb.example.edu",), {})
        job = {
            "id": "c" * 32,
            "state": "queued",
            "request": {
                "url": "https://bbb.example.edu/rooms/test/join",
                "password": "12345",
                "bot_name": "КПІ Запис пар бот",
                "max_seconds": 30,
            },
        }
        recorder.save(job)
        await asyncio.wait_for(recorder.record(job), 45)
        result = recorder.read(job["id"])
        assert result["state"] == "done", result
        media = recorder.path(job["id"]) / "recording.mkv"
        duration = await probe(media)
        assert 3 <= duration < 15, duration
        process = await asyncio.create_subprocess_exec(
            "ffmpeg",
            "-nostdin",
            "-i",
            str(media),
            "-af",
            "volumedetect",
            "-vn",
            "-f",
            "null",
            "-",
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
        _, stderr = await process.communicate()
        match = re.search(rb"mean_volume: (-?[\d.]+) dB", stderr)
        assert match and float(match[1]) > -50, "Audio is missing or silent"
        print(
            json.dumps(
                {
                    "synthetic_bbb_join": "ok",
                    "custom_name_and_password": "ok",
                    "recording_consent": os.getenv("BBB_SMOKE_CONSENT_NAME", "consent"),
                    "video_seconds": duration,
                    "audio_mean_db": float(match[1]),
                    "auto_stop": "ok",
                }
            )
        )


if __name__ == "__main__":
    asyncio.run(main())
