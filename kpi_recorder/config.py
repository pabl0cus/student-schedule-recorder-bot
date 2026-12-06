from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import load_dotenv

from .forum import MAX_FORUM_VIDEO_BYTES, ForumRoute, load_forum_routes

DEFAULT_NAME = "Бот запису занять"
HARD_RECORDING_LIMIT_SECONDS = 2 * 3600


def csv(value: str) -> tuple[str, ...]:
    return tuple(item.strip() for item in value.split(",") if item.strip())


@dataclass(frozen=True)
class Settings:
    telegram_token: str = field(default="", repr=False)
    allowed_users: frozenset[int] = frozenset()
    telegram_admin_users: frozenset[int] = field(default=frozenset(), repr=False)
    forum_routes: tuple[ForumRoute, ...] = field(default=(), repr=False)
    forum_video_max_bytes: int = 0
    vexa_base: str = "http://vexa:8095"
    vexa_workers: tuple[str, ...] = ()
    vexa_token: str = field(default="", repr=False)
    schedule_base: str = ""
    schedule_origin: str = ""
    schedule_groups: dict[str, str] = field(default_factory=dict)
    schedule_token: str = field(default="", repr=False)
    data_dir: Path = Path("data")
    bbb_base: str = ""
    bbb_token: str = field(default="", repr=False)
    bbb_hosts: tuple[str, ...] = ()
    max_recording_seconds: int = HARD_RECORDING_LIMIT_SECONDS
    max_upload_bytes: int = 500 * 1024 * 1024
    max_download_bytes: int = 4 * 1024 * 1024 * 1024
    max_active_jobs: int = 1
    max_user_jobs: int = 1

    @property
    def vexa_urls(self) -> tuple[str, ...]:
        return self.vexa_workers or ((self.vexa_base,) if self.vexa_base else ())

    @classmethod
    def from_env(cls) -> Settings:
        load_dotenv()
        try:
            groups = json.loads(os.getenv("SCHEDULE_GROUPS_JSON") or "{}")
            if not isinstance(groups, dict) or any(
                not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", key)
                or not isinstance(label, str)
                or not label.strip()
                or len(label) > 64
                for key, label in groups.items()
            ):
                raise ValueError
            groups = {key: label.strip() for key, label in groups.items()}
            if len({label.casefold() for label in groups.values()}) != len(groups):
                raise ValueError
        except ValueError:
            raise ValueError("SCHEDULE_GROUPS_JSON must map schedule group IDs to unique labels") from None
        return cls(
            telegram_token=os.getenv("TELEGRAM_BOT_TOKEN", ""),
            allowed_users=frozenset(int(x) for x in csv(os.getenv("TELEGRAM_ALLOWED_USER_IDS", ""))),
            telegram_admin_users=frozenset(int(x) for x in csv(os.getenv("TELEGRAM_ADMIN_USER_IDS", ""))),
            forum_routes=load_forum_routes(os.getenv("TELEGRAM_FORUM_ROUTES_JSON") or "[]"),
            forum_video_max_bytes=int(os.getenv("TELEGRAM_FORUM_VIDEO_MAX_BYTES") or "0"),
            vexa_base=os.getenv("VEXA_WORKER_URL", cls.vexa_base).rstrip("/"),
            vexa_workers=tuple(x.rstrip("/") for x in csv(os.getenv("VEXA_WORKER_URLS", ""))),
            vexa_token=os.getenv("VEXA_WORKER_TOKEN", ""),
            schedule_base=os.getenv("SCHEDULE_API_BASE", cls.schedule_base).rstrip("/"),
            schedule_origin=os.getenv("SCHEDULE_ORIGIN", cls.schedule_origin).rstrip("/"),
            schedule_groups=groups,
            schedule_token=os.getenv("SCHEDULE_API_TOKEN", ""),
            data_dir=Path(os.getenv("DATA_DIR", "data")),
            bbb_base=os.getenv("BBB_WORKER_URL", "").rstrip("/"),
            bbb_token=os.getenv("BBB_WORKER_TOKEN", ""),
            bbb_hosts=tuple(x.lower() for x in csv(os.getenv("BBB_ALLOWED_HOSTS", ""))),
            max_recording_seconds=int(os.getenv("MAX_RECORDING_SECONDS", "7200")),
            max_upload_bytes=int(os.getenv("MAX_UPLOAD_BYTES", str(cls.max_upload_bytes))),
            max_download_bytes=int(os.getenv("MAX_DOWNLOAD_BYTES", str(cls.max_download_bytes))),
            max_active_jobs=int(os.getenv("MAX_ACTIVE_JOBS", "1")),
            max_user_jobs=int(os.getenv("MAX_USER_JOBS", "1")),
        )

    def validate(self) -> None:
        if self.max_recording_seconds < 30:
            raise ValueError("MAX_RECORDING_SECONDS must be at least 30")
        if self.max_recording_seconds > HARD_RECORDING_LIMIT_SECONDS:
            raise ValueError("MAX_RECORDING_SECONDS cannot exceed 7200 (2 hours)")
        if not self.telegram_token or not self.allowed_users:
            raise ValueError("Set TELEGRAM_BOT_TOKEN and TELEGRAM_ALLOWED_USER_IDS in .env")
        if not self.telegram_admin_users <= self.allowed_users:
            raise ValueError("TELEGRAM_ADMIN_USER_IDS must be a subset of TELEGRAM_ALLOWED_USER_IDS")
        if not 0 <= self.forum_video_max_bytes <= MAX_FORUM_VIDEO_BYTES:
            raise ValueError(f"TELEGRAM_FORUM_VIDEO_MAX_BYTES must be between 0 and {MAX_FORUM_VIDEO_BYTES}")
        for name, value in (
            ("SCHEDULE_API_BASE", self.schedule_base),
            ("SCHEDULE_ORIGIN", self.schedule_origin),
        ):
            url = urlsplit(value)
            if (
                url.scheme not in ("http", "https")
                or not url.hostname
                or url.username
                or url.password
                or url.query
                or url.fragment
                or (name == "SCHEDULE_ORIGIN" and url.path)
            ):
                raise ValueError(f"{name} must be an HTTP(S) URL without credentials, query or fragment")
        if self.vexa_urls and not self.vexa_token:
            raise ValueError("Run scripts/configure.py to generate the local Vexa worker token")
        if not self.vexa_urls and not self.bbb_base:
            raise ValueError("Configure the Vexa or BBB worker")
        if self.bbb_base and (not self.bbb_token or not self.bbb_hosts):
            raise ValueError("BBB_WORKER_TOKEN and BBB_ALLOWED_HOSTS are required for BBB")
        if len(set(self.vexa_urls)) != len(self.vexa_urls):
            raise ValueError("VEXA_WORKER_URLS must contain unique worker addresses")
        for value in (*self.vexa_urls, self.bbb_base):
            if value and (urlsplit(value).scheme not in ("http", "https") or not urlsplit(value).hostname):
                raise ValueError("Worker URLs must use HTTP(S)")
        if (
            min(
                self.max_recording_seconds,
                self.max_upload_bytes,
                self.max_download_bytes,
                self.max_active_jobs,
                self.max_user_jobs,
            )
            <= 0
        ):
            raise ValueError("Resource limits must be positive")
