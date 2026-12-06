"""One Vexa recording: admission, capture, participant/silence checks and leave."""

from __future__ import annotations

import asyncio
import os
import time

from ...attendance import MeetAttendance, participant_count
from ...config import HARD_RECORDING_LIMIT_SECONDS
from ...integrations.errors import RemoteError
from ...parsing import UserError, platform_for, with_password
from ...silence import AudioSilence
from ..resources import disk_exhausted, ensure_space
from .constants import PENDING


def failure_warning(meeting: dict, *, recording_started: bool) -> str:
    if meeting.get("platform") == "zoom" and not recording_started:
        data = meeting.get("data")
        details = data if isinstance(data, dict) else {}
        reasons = (meeting.get("reason"), details.get("reason"), details.get("last_error"))
        if any(isinstance(reason, str) and "zoom_requires_rtms" in reason.lower() for reason in reasons):
            return (
                "Zoom не дозволив вхід через вебклієнт. Для цієї конференції потрібен Zoom RTMS "
                "з відповідним планом і дозволами. У цьому боті RTMS недоступний."
            )
        if any(
            isinstance(reason, str) and "zoom_web_join_unavailable" in reason.lower() for reason in reasons
        ):
            return "Вебвхід у цю конференцію Zoom недоступний. Звернись до організатора."
    return "Vexa завершила підключення з помилкою; збережено доступну частину."


async def record(recorder, job: dict):
    process = None
    audio_task = None
    silence = AudioSilence()
    job["request"]["max_seconds"] = min(job["request"]["max_seconds"], HARD_RECORDING_LIMIT_SECONDS)
    attendance = MeetAttendance(grace_seconds=float(os.getenv("MEET_ALONE_GRACE_SECONDS", "120")))
    try:
        await recorder.plan(job)
        if job["state"] not in PENDING:
            return
        meeting = await recorder.api.request("GET", f"/meetings/{job['meeting_id']}")
        job["stop_requested"] = job.get("stop_requested") or recorder.read(job["id"]).get("stop_requested")
        if not job.get("spawn_sent") and not job.get("stop_requested"):
            ensure_space(recorder.folder, job["request"]["max_seconds"])
            # Persist BEFORE sending: recovery polls the known planned record, never spawns twice.
            job["spawn_sent"] = time.time()
            recorder.save(job)
            request = job["request"]
            url = with_password({**request, "platform": platform_for(request["url"])})
            result = await recorder.api.request(
                "POST",
                "/bots",
                json={
                    "platform": meeting["platform"],
                    "native_meeting_id": meeting["native_meeting_id"],
                    "meeting_url": url,
                    "bot_name": request["bot_name"],
                    "passcode": request.get("password"),
                    "transcribe_enabled": False,
                    "recording_enabled": False,
                    # Vexa's unconditional silence timer cannot check the
                    # participant count. Keep it beyond our recording cap.
                    "automatic_leave": {"max_time_left_alone": (request["max_seconds"] + 60) * 1000},
                },
            )
            if result["id"] != job["meeting_id"]:
                # The dedicated account should make this impossible. Track the actual spawn for cleanup.
                job.update(
                    meeting_id=result["id"],
                    stop_requested=True,
                    warning="Vexa повернула інший запис конференції; запис зупинено.",
                )
                recorder.save(job)
        while True:
            current = recorder.read(job["id"])
            job["stop_requested"] = job.get("stop_requested") or current.get("stop_requested", False)
            meeting = await recorder.api.request("GET", f"/meetings/{job['meeting_id']}")
            status = meeting["status"]
            if status in ("completed", "failed"):
                if status == "failed":
                    job["warning"] = failure_warning(
                        meeting, recording_started=bool(job.get("recording_started"))
                    )
                break
            if status == "active" and meeting["platform"] == "google_meet":
                count = participant_count(
                    recorder.folder, job["meeting_id"], job.get("spawn_sent", 0), time.time()
                )
                reason = attendance.observe(count, time.monotonic(), silence.silent_since)
                if job.get("participant_count") != count:
                    job["participant_count"] = count
                    recorder.save(job)
                if reason:
                    job.update(stop_requested=True, stop_reason=reason)
            else:
                attendance.observe(None, time.monotonic())
            elapsed = time.time() - job.get("spawn_sent", job["plan_sent"])
            if status != "active" and not job.get("recording_started") and elapsed > 600:
                job.update(
                    stop_requested=True,
                    warning="Не вдалося увійти за 10 хвилин. Перевір допуск і пароль.",
                )
            if (
                job.get("recording_started")
                and time.time() - job["recording_started"] >= job["request"]["max_seconds"]
            ):
                job.update(stop_requested=True, stop_reason="duration_limit")
            if job.get("stop_requested"):
                job["state"] = "finishing"
                recorder.save(job)
                await recorder.api.stop(meeting)
                if status in ("idle", "scheduled"):
                    break
            elif status == "active" and process is None:
                process = await recorder.capture(job)
                if getattr(process, "stderr", None) is not None:
                    audio_task = asyncio.create_task(silence.consume(process.stderr))
                job.update(state="recording", recording_started=time.time())
                recorder.save(job)
            if process:
                path = recorder.path(job["id"]) / "recording.mkv"
                if disk_exhausted(recorder.folder):
                    job.update(
                        stop_requested=True,
                        stop_reason="low_disk_space",
                        warning="На сервері закінчується місце. Збережено доступну частину запису.",
                    )
                if process.returncode is not None or (path.exists() and path.stat().st_size > 4 * 1024**3):
                    job["stop_requested"] = True
            await asyncio.sleep(2)
    except RemoteError as exc:
        if exc.status == 404 and job.get("meeting_id") and not process:
            await recorder.finish(job, job.get("warning") or "Конференція Vexa більше недоступна.")
            return
        # A definitely refused request has not joined; network/5xx are uncertain.
        if 400 <= exc.status < 500 and not job.get("spawn_sent"):
            await recorder.finish(job, "Vexa відхилила посилання або сервер зайнятий. Перевір /status.")
            return
        if process:
            job.update(stop_requested=True, warning="Зв’язок із Vexa перервано; збережено частину запису.")
            recorder.save(job)
        elif 400 <= exc.status < 500:
            job.update(stop_requested=True, warning="Vexa відхилила вхід. Перевір посилання і пароль.")
            recorder.save(job)
        raise
    except asyncio.CancelledError:
        job.update(stop_requested=True, warning="Сервіс зупинено; збережено частину запису.")
        recorder.save(job)
        raise
    except UserError as exc:
        job.update(stop_requested=True, warning=str(exc))
        recorder.save(job)
        raise
    except Exception:
        job.update(stop_requested=True, warning="Помилка захоплення відео; зупиняю конференцію.")
        recorder.save(job)
        raise
    finally:
        if process and process.returncode is None:
            try:
                process.stdin.write(b"q\n")
                await process.stdin.drain()
                await asyncio.wait_for(process.wait(), 30)
            except (TimeoutError, BrokenPipeError, ConnectionResetError):
                process.kill()
                await process.wait()
        if audio_task:
            try:
                await asyncio.wait_for(audio_task, 5)
            except TimeoutError:
                pass
    await recorder.finish(job, job.get("warning"))
