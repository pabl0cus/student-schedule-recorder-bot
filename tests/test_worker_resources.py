import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from kpi_recorder.parsing import UserError
from kpi_recorder.persistence.locking import process_lock
from kpi_recorder.workers import resources


def test_disk_guards_preserve_original_and_leave_room_for_finishing(tmp_path, monkeypatch):
    original = tmp_path / "recording.mkv"
    original.write_bytes(b"retained original")
    free = [1024**3]
    monkeypatch.setattr(resources.shutil, "disk_usage", lambda _: SimpleNamespace(free=free[0]))
    monkeypatch.setenv("RECORDING_TARGET_BYTES_PER_HOUR", "100000000")
    resources.ensure_space(tmp_path, 7200)
    free[0] -= 1
    with pytest.raises(UserError, match="недостатньо місця"):
        resources.ensure_space(tmp_path, 7200)
    assert not resources.disk_exhausted(tmp_path)
    free[0] = resources.LOW_DISK_BYTES - 1
    assert resources.disk_exhausted(tmp_path)
    assert original.read_bytes() == b"retained original"


def test_worker_lock_is_exclusive_and_released_after_failure(tmp_path):
    with pytest.raises(ValueError, match="startup failed"):
        with process_lock(tmp_path):
            with pytest.raises(RuntimeError, match="Another process"):
                with process_lock(tmp_path):
                    pytest.fail("A second owner acquired the directory")
            raise ValueError("startup failed")
    with process_lock(tmp_path):
        pass


@pytest.mark.parametrize("provider", ["bbb", "vexa"])
async def test_quarantined_job_blocks_admission_but_preserves_identity(provider, tmp_path, monkeypatch):
    from kpi_recorder.workers.bbb import api as bbb
    from kpi_recorder.workers.vexa import api as vexa

    async def idle_loop(self):
        await asyncio.Event().wait()

    @asynccontextmanager
    async def browser_available():
        yield

    monkeypatch.setattr(bbb, "browser_context", browser_available)
    module = bbb if provider == "bbb" else vexa
    recorder_class = bbb.Recorder if provider == "bbb" else vexa.VexaRecorder
    monkeypatch.setattr(recorder_class, "loop", idle_loop)
    monkeypatch.setenv(provider.upper() + "_WORKER_TOKEN", "test-worker-token")
    monkeypatch.setenv(provider.upper() + "_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("BBB_ALLOWED_HOSTS", "bbb.example.edu")
    monkeypatch.delenv("MINIO_ENDPOINT", raising=False)
    monkeypatch.setattr(vexa, "provision_key", AsyncMock(return_value="test-key"))
    job_id = "a" * 32
    folder = tmp_path / job_id
    folder.mkdir()
    (folder / "job.json").write_text("{broken")
    body = {
        "url": "https://bbb.example.edu/rooms/abc/join"
        if provider == "bbb"
        else "https://meet.google.com/abc-defg-hij",
        "bot_name": "Test recorder",
        "max_seconds": 7200,
    }
    app = module.create_app()
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app),
            base_url="http://worker",
            headers={"Authorization": "Bearer test-worker-token"},
        ) as client:
            assert (await client.get("/healthz")).status_code == 503
            old = await client.put("/jobs/" + job_id, json=body)
            assert old.status_code == 200 and old.json()["state"] == "failed"
            assert (await client.put("/jobs/" + "b" * 32, json=body)).status_code == 503
            assert len(list(folder.glob("job.corrupt-*.json"))) == 1
