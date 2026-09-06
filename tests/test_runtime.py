import asyncio
import sqlite3
from dataclasses import replace

import pytest

from kpi_recorder.runtime import supervise


@pytest.mark.parametrize(
    "field,value",
    [
        ("max_recording_seconds", 10),
        ("max_download_bytes", -1),
        ("max_upload_bytes", 0),
        ("max_recording_seconds", 7201),
    ],
)
def test_invalid_resource_limits_fail_before_start(settings, field, value):
    with pytest.raises(ValueError):
        replace(settings, **{field: value}).validate()


async def test_supervisor_reports_failure_recovers_and_cancels_child(caplog):
    attempts, errors = [], {}
    closed = asyncio.Event()

    async def operation():
        attempts.append(True)
        if len(attempts) == 1:
            raise ValueError("private")
        try:
            await asyncio.Event().wait()
        finally:
            closed.set()

    task = asyncio.create_task(supervise(operation, errors, "test", retry_seconds=0.02, stable_seconds=0.01))
    try:
        async with asyncio.timeout(2):
            while len(attempts) < 2 or errors:
                await asyncio.sleep(0.001)
        assert "ValueError; restarting" in caplog.text
        assert "private" not in caplog.text
        assert len(attempts) == 2 and errors == {}
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    assert closed.is_set()


async def test_bot_start_failure_closes_database_http_and_releases_lock(settings, monkeypatch):
    from kpi_recorder.app import create_app
    from kpi_recorder.persistence.locking import process_lock
    from kpi_recorder.service import Service

    def failed_start(self):
        raise ValueError("startup failed")

    monkeypatch.setattr(Service, "start", failed_start)
    app = create_app(settings)
    with pytest.raises(ValueError, match="startup failed"):
        async with app.router.lifespan_context(app):
            pytest.fail("Startup should fail")
    assert app.state.service.client.is_closed
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        app.state.store.db.execute("SELECT 1")
    with process_lock(settings.data_dir, "service.lock"):
        pass
