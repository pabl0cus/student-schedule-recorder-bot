import json
import shutil
from dataclasses import replace

import httpx
import pytest

from kpi_recorder.media import download, prepare, probe, run_process
from kpi_recorder.parsing import UserError


async def test_download_stream_limit_and_partial_cleanup(settings, tmp_path):
    settings = replace(settings, max_download_bytes=5)
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, content=b"123456"))
    ) as client:
        with pytest.raises(UserError):
            await download(
                settings,
                {"url": "http://vexa:8095/jobs/test/media", "worker": "vexa"},
                tmp_path / "video.mp4",
                client,
            )
    assert not (tmp_path / "video.mp4").exists()
    assert not (tmp_path / "video.part").exists()


async def test_reject_download_redirect_to_private_host(settings, tmp_path):
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda request: httpx.Response(302, headers={"Location": "http://127.0.0.1/admin"})
        )
    ) as client:
        with pytest.raises(UserError):
            await download(
                settings,
                {"url": "http://vexa:8095/jobs/test/media", "worker": "vexa"},
                tmp_path / "video.mp4",
                client,
            )


async def test_successful_atomic_download(settings, tmp_path):
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, content=b"test-video"))
    ) as client:
        target = tmp_path / "video.mp4"
        await download(
            settings, {"url": "http://vexa:8095/jobs/test/media", "worker": "vexa"}, target, client
        )
    assert target.read_bytes() == b"test-video"


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="FFmpeg integration runs in the Docker test image")
async def test_real_video_with_audio_transcode_and_probe(tmp_path):
    source, target = tmp_path / "source.mkv", tmp_path / "upload.mp4"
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
        "sine=frequency=440:sample_rate=48000",
        "-t",
        "3",
        "-c:v",
        "libx264",
        "-threads",
        "1",
        "-c:a",
        "aac",
        str(source),
    )
    result = await prepare(source, target, 512_000)
    assert result == target
    duration = await probe(target)
    assert 0 < target.stat().st_size <= 512_000
    assert 2.9 < duration < 3.5


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="FFmpeg integration runs in Docker")
async def test_remux_preserves_resolution_frames_and_audio_without_hourly_cap(tmp_path):
    source, target = tmp_path / "motion.mkv", tmp_path / "upload.mp4"
    await run_process(
        "ffmpeg",
        "-nostdin",
        "-v",
        "error",
        "-f",
        "lavfi",
        "-i",
        "testsrc2=size=1920x1080:rate=24",
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=620:sample_rate=48000",
        "-t",
        "2",
        "-c:v",
        "libx264",
        "-threads",
        "2",
        "-preset",
        "ultrafast",
        "-crf",
        "18",
        "-c:a",
        "aac",
        str(source),
    )
    original_size = source.stat().st_size
    duration = await probe(source)
    assert duration * 100_000_000 / 3600 < original_size < 10_000_000
    result = await prepare(source, target, 10_000_000)
    assert result == target
    assert target.stat().st_size > await probe(target) * 100_000_000 / 3600
    assert source.stat().st_size == original_size
    streams = json.loads(
        await run_process("ffprobe", "-v", "error", "-show_streams", "-of", "json", str(target))
    )["streams"]
    assert {s["codec_name"] for s in streams} == {"h264", "aac"}
    video = next(s for s in streams if s["codec_type"] == "video")
    assert (video["width"], video["height"], video["r_frame_rate"]) == (1920, 1080, "24/1")
    for stream in ("0:v:0", "0:a:0"):
        hashes = [
            await run_process(
                "ffmpeg",
                "-v",
                "error",
                "-i",
                str(path),
                "-map",
                stream,
                "-c",
                "copy",
                "-f",
                "hash",
                "-hash",
                "sha256",
                "-",
            )
            for path in (source, target)
        ]
        assert hashes[0] == hashes[1]
    assert not list(tmp_path.glob("*.partial.mp4"))


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="FFmpeg integration runs in Docker")
async def test_corrupt_video_rejected(tmp_path):
    media = tmp_path / "bad.mp4"
    media.write_bytes(b"not a video")
    with pytest.raises(UserError):
        await prepare(media, tmp_path / "out.mp4", 1024)
