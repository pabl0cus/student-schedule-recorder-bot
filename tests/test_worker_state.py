import asyncio
import copy
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from kpi_recorder.bbb_worker import Recorder
from kpi_recorder.workers.state import RecordingState


def item():
    return {
        "id": "a" * 32,
        "state": "recording",
        "request": {
            "url": "https://meet.google.com/abc-defg-hij",
            "bot_name": "Test",
            "max_seconds": 7200,
        },
    }


def test_concurrent_stop_and_stale_writes_preserve_stop_and_valid_json(tmp_path):
    state = RecordingState(tmp_path)
    job = item()
    state.save(job)
    barrier = threading.Barrier(8)

    def write(index):
        stale = copy.deepcopy(job)
        barrier.wait(timeout=3)
        if index == 0:
            state.request_stop(job["id"])
        else:
            for version in range(10):
                stale["participant_count"] = index + version
                state.save(stale)

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(write, range(8)))
    result = json.loads((tmp_path / job["id"] / "job.json").read_text())
    assert result["stop_requested"] is True
    assert not list((tmp_path / job["id"]).glob(".job-*"))
    assert (tmp_path / job["id"] / "job.json").stat().st_mode & 0o777 == 0o600


def test_cancelled_queued_job_cannot_be_resurrected_by_stale_snapshot(tmp_path):
    state = RecordingState(tmp_path)
    job = {**item(), "state": "queued"}
    state.save(job)
    state.request_stop(job["id"])
    job["state"] = "joining"
    state.save(job)
    assert job["state"] == "failed" and "request" not in job
    assert state.read(job["id"])["stop_requested"]


@pytest.mark.parametrize("content", ["{broken", "[]", '{"id":"wrong","state":"recording"}'])
async def test_corrupt_job_keeps_identity_and_does_not_crash_loop(tmp_path, content):
    recorder = Recorder(tmp_path, (), {})
    job = item()
    folder = recorder.path(job["id"])
    folder.mkdir()
    (folder / "job.json").write_text(content)
    recorder.all()
    assert recorder.requires_recovery()
    result = recorder.read(job["id"])
    assert result["state"] == "failed" and result["recovery_required"]
    assert next(folder.glob("job.corrupt-*.json")).read_text() == content
    task = asyncio.create_task(recorder.loop())
    await asyncio.sleep(0.02)
    assert not task.done()
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    # An idempotent create with the old ID must not replace the quarantine tombstone.
    recorder.save(job)
    assert recorder.read(job["id"])["recovery_required"]


def test_archive_keeps_lookup_idempotency_and_failed_original(tmp_path):
    state = RecordingState(tmp_path)
    job = {"id": "a" * 32, "state": "failed", "finished_at": time.time() - 91 * 86400}
    state.save(job)
    (state.path(job["id"]) / "recording.mkv").write_bytes(b"retained-original")
    state.maintain()
    assert state.all() == []
    assert state.read(job["id"]) == job
    assert (state.path(job["id"]) / "recording.mkv").read_bytes() == b"retained-original"
    state.save({**item(), "state": "queued"})
    assert state.read(job["id"])["state"] == "failed"
