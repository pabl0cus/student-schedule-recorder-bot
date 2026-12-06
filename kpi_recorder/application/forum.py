"""Queue confirmed forum posts and retain eligible attachments until delivery."""

from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path

from ..config import Settings
from ..forum import forum_plan
from ..integrations.schedule import Schedule
from ..store import Store

ATTACHMENT_NAME = re.compile(r"[a-f0-9]{64}\.mp4")


def approved_targets(settings: Settings, job: dict) -> tuple[set[tuple[int, int]], int]:
    if job.get("hide_forum") or job["user_id"] not in settings.allowed_users:
        return set(), 0
    approved = job.get("forum_plan")
    current = forum_plan(settings, job["lesson"]) if approved else None
    if not current:
        return set(), 0
    # Labels are part of the confirmation. A changed route cannot expand the original approval.
    original = {tuple(target) for target in approved["targets"]}
    targets = {
        (chat, thread) for chat, thread, label in current["targets"] if (chat, thread, label) in original
    }
    return targets, min(approved["video_max_bytes"], current["video_max_bytes"])


def keep_attachment(settings: Settings, media: Path, name: str, limit: int) -> str | None:
    if not limit:
        return None
    try:
        if not 0 < media.stat().st_size <= limit:
            return None
        folder = settings.data_dir / "forum-media"
        folder.mkdir(mode=0o700, exist_ok=True)
        try:
            os.link(media, folder / name)
        except FileExistsError:
            pass  # Same job and source already staged before an interrupted commit.
        return name
    except OSError:
        return None  # Site upload is complete; the topic can still receive the link.


def queue_forum_posts(
    settings: Settings, store: Store, schedule: Schedule, job: dict, media_folder: Path
) -> None:
    targets, limit = approved_targets(settings, job)
    if not targets:
        return
    lesson = job["lesson"]
    receipts = job["uploaded"]
    confirmed_media = set(job.get("forum_media_sources", []))
    for part, (source, receipt) in enumerate(receipts.items(), 1):
        recording = receipt["id"]
        marker = hashlib.sha256(f"{job['id']}:{recording}".encode()).hexdigest()
        link = schedule.link(recording)
        text = (
            f"{lesson['lesson_type_label']} · {lesson['lesson_title'][:250]}\n"
            f"{lesson['recorded_at']}"
            + (f" · Частина {part}/{len(receipts)}" if len(receipts) > 1 else "")
            + f"\n\n{link}"
        )
        short_id = hashlib.sha256(source.encode()).hexdigest()[:16]
        media = media_folder / f"{short_id}-upload.mp4"
        attachment = (
            keep_attachment(settings, media, f"{marker}.mp4", limit) if source in confirmed_media else None
        )
        for chat, thread in sorted(targets):
            delivery_id = hashlib.sha256(f"{marker}:{chat}:{thread}".encode()).hexdigest()
            store.outbox.emit(
                f"forum:{delivery_id}",
                chat,
                text,
                thread_id=thread,
                forum_job=job["id"],
                attachment=attachment,
            )


def attachment_for(settings: Settings, name: str | None, limit: int) -> Path | None:
    if name and limit and ATTACHMENT_NAME.fullmatch(name):
        path = settings.data_dir / "forum-media" / name
        try:
            if not path.is_symlink() and path.is_file() and 0 < path.stat().st_size <= limit:
                return path
        except OSError:
            pass
    return None


def prune_forum_media(settings: Settings, store: Store) -> None:
    pending = store.outbox.live_attachments()
    for path in (settings.data_dir / "forum-media").glob("*.mp4"):
        if ATTACHMENT_NAME.fullmatch(path.name) and path.name not in pending:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass  # Retry on the next maintenance pass.
