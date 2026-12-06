"""Opt-in routing of a schedule occurrence to configured Telegram forum topics."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .config import Settings

MAX_FORUM_VIDEO_BYTES = 50_000_000


@dataclass(frozen=True)
class ForumRoute:
    chat_id: int
    thread_id: int
    label: str
    group_ids: frozenset[str]
    lesson_types: frozenset[str]


def load_forum_routes(value: str) -> tuple[ForumRoute, ...]:
    try:
        items = json.loads(value)
        if not isinstance(items, list):
            raise ValueError
        routes = []
        labels = {}
        for item in items:
            chat, thread, label = item["chat_id"], item["thread_id"], item["label"]
            groups, types = item["group_ids"], item["lesson_types"]
            if (
                type(chat) is not int
                or not -(2**52) < chat < 0
                or type(thread) is not int
                or not 0 < thread < 2**31
                or not isinstance(label, str)
                or not 1 <= len(label.strip()) <= 80
                or not label.isprintable()
                or not isinstance(groups, list)
                or not groups
                or not all(isinstance(g, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", g) for g in groups)
                or not isinstance(types, list)
                or not types
                or not all(t in ("lec", "prac", "lab") for t in types)
            ):
                raise ValueError
            label = label.strip()
            if labels.setdefault((chat, thread), label) != label:
                raise ValueError
            routes.append(ForumRoute(chat, thread, label, frozenset(groups), frozenset(types)))
        return tuple(routes)
    except (KeyError, TypeError, ValueError):
        raise ValueError("Invalid TELEGRAM_FORUM_ROUTES_JSON; see the forum configuration example") from None


def forum_plan(settings: Settings, lesson: dict) -> dict | None:
    if not settings.forum_routes:
        return None
    groups = {
        str(group["id"])
        for group in (lesson.get("groups") or [])
        if isinstance(group, dict) and group.get("id") is not None
    }
    targets = {
        (route.chat_id, route.thread_id): route.label
        for route in settings.forum_routes
        if lesson.get("lesson_type") in route.lesson_types and route.group_ids & groups
    }
    if not targets:
        return None
    return {
        "targets": [[chat, thread, label] for (chat, thread), label in sorted(targets.items())],
        "video_max_bytes": settings.forum_video_max_bytes,
    }
