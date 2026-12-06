"""Exercise the bot HTTP client against a temporary instance of the actual schedule backend.

Mount its transcription_service directory read-only at /schedule and set PYTHONPATH=/app:/schedule.
Only a temporary DB and generated video are written. No live site is contacted.
"""

import asyncio
import json
import os
import socket
import tempfile
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import httpx
import uvicorn

from kpi_recorder.clients import Schedule
from kpi_recorder.config import Settings
from kpi_recorder.media import run_process


async def main():
    with tempfile.TemporaryDirectory() as directory:
        folder = Path(directory)
        # app.main has a default app at module import. Point even that instance at scratch data.
        os.environ["TRANSCRIPTION_DATA_DIR"] = str(folder / "import-data")
        from app.config import Settings as ScheduleSettings
        from app.main import create_app
        from app.schedule_history import KYIV

        backend = create_app(
            settings=ScheduleSettings(
                data_dir=folder / "backend",
                allowed_hosts=("127.0.0.1",),
                allowed_origins=("https://schedule.example.org",),
                audio_preparation_enabled=False,
            ),
            start_worker=False,
            start_audio_preparer=False,
        )
        repository = backend.state.repository
        week, now = date(2026, 9, 7), datetime(2026, 9, 7, 8, tzinfo=KYIV)
        backend.state.schedule_history.clock = lambda: now
        repository.observe_schedule_week(
            scope_type="group",
            scope_id="test-group",
            scope_label="ТЕСТ-01",
            week=week,
            schedule={
                "scheduleWeek": "firstWeek",
                "days": [
                    {
                        "day": "Пн",
                        "pairs": [
                            {
                                "name": "Тестова дискретна математика",
                                "time": "08:30:00",
                                "tag": "lec",
                                "type": "Лек",
                                "dates": [],
                                "groups": [{"id": "test-group", "name": "ТЕСТ-01"}],
                                "lecturer": {"id": "teacher", "name": "Тестовий викладач"},
                            }
                        ],
                    }
                ],
            },
            slots=["08:30:00"],
            now=now,
        )
        snapshot = repository.with_lesson_codes(
            repository.with_occurrence_ids(
                repository.get_resolved_schedule(scope_type="group", scope_id="test-group", week=week),
            ),
            now=now,
        )
        code = snapshot["schedule"]["days"][0]["pairs"][0]["lessonCode"]["value"]
        media = folder / "source.mp4"
        await run_process(
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=320x240:rate=12",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440",
            "-t",
            "2",
            "-c:v",
            "libx264",
            "-threads",
            "1",
            "-c:a",
            "aac",
            str(media),
        )
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(backend, log_level="error", access_log=False))
        task = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            while not server.started and not task.done():
                await asyncio.sleep(0.01)
            assert server.started
            async with httpx.AsyncClient(timeout=20) as http:
                client = Schedule(
                    Settings(
                        schedule_base=f"http://127.0.0.1:{port}",
                        schedule_origin="https://schedule.example.org",
                    ),
                    http,
                )
                with patch("kpi_recorder.integrations.schedule.datetime", wraps=datetime) as clock:
                    clock.now.return_value = now
                    [choice] = await client.today_lessons("test-group")
                assert choice["code"] == code
                lesson = await client.resolve(code, week_start=choice["week_start"])
                assert choice["occurrence_id"] == lesson["occurrence_id"]
                assert lesson["groups"] == [{"id": "test-group", "name": "ТЕСТ-01"}]
                # This is the crucial invariant: upload after the short code's week is over.
                now += timedelta(days=7)
                expired = await http.get(f"http://127.0.0.1:{port}/lesson-codes/{code}")
                assert expired.status_code == 404
                uploaded = await client.upload(media, "kpi-contract-test.mp4", lesson["upload_fields"])
                assert uploaded["lesson_key"] == lesson["occurrence_id"]
                assert uploaded["recorded_at"] == "2026-09-07"
                found = await client.find_upload(lesson["occurrence_id"], "kpi-contract-test.mp4")
                assert found["id"] == uploaded["id"]
                counts = await http.post(
                    f"http://127.0.0.1:{port}/materials/counts",
                    headers=client.headers,
                    json={
                        "items": [
                            {
                                "id": "lesson",
                                "lesson_keys": [lesson["occurrence_id"]],
                                "recorded_at": "2026-09-07",
                            }
                        ]
                    },
                )
                assert counts.json() == {"lesson": 1}
                saved = repository.get(uploaded["id"])
                assert saved["lecturer_name"] == "Тестовий викладач"
                print(
                    json.dumps(
                        {
                            "actual_schedule_backend": "ok",
                            "link_first_snapshot": "ok",
                            "upload_after_code_expiry": "ok",
                            "material_count": 1,
                            "file_bytes": media.stat().st_size,
                        }
                    )
                )
        finally:
            server.should_exit = True
            await task
            listener.close()


if __name__ == "__main__":
    asyncio.run(main())
