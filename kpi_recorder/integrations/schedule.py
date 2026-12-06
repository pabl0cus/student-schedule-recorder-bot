"""Resolve lesson occurrences and publish their recordings."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import quote, urlencode
from zoneinfo import ZoneInfo

import httpx

from ..config import Settings
from ..parsing import UserError
from .errors import RemoteError


class Schedule:
    def __init__(self, settings: Settings, client: httpx.AsyncClient):
        self.settings, self.client = settings, client

    @property
    def headers(self):
        result = {"Origin": self.settings.schedule_origin, "X-KPI-Local-Request": "1"}
        if self.settings.schedule_token:
            result["Authorization"] = f"Bearer {self.settings.schedule_token}"
        return result

    async def resolve(self, code: str, *, week_start: str | None = None) -> dict:
        try:
            response = await self.client.get(
                f"{self.settings.schedule_base}/lesson-codes/{code}",
                params={"week_start": week_start} if week_start else {},
                headers=self.headers,
            )
            if response.status_code in (404, 409, 410):
                raise UserError(
                    "Цей код уже не діє або пару не знайдено. Скопіюй актуальний код із розкладу."
                )
            response.raise_for_status()
            result = response.json()
            fields = result["upload_fields"]
            if not fields["lesson_key"].startswith("occ:") or not fields["recorded_at"]:
                raise ValueError
            return result
        except (httpx.HTTPError, AttributeError, KeyError, TypeError, ValueError):
            raise UserError("Не вдалося перевірити код у розкладі. Спробуй ще раз трохи пізніше.") from None

    async def today_lessons(self, group: str) -> list[dict]:
        day = datetime.now(ZoneInfo("Europe/Kyiv")).date()
        week = (day - timedelta(days=day.weekday())).isoformat()
        date = day.isoformat()
        weekday = ("Пн", "Вв", "Ср", "Чт", "Пт", "Сб", "Нд")[day.weekday()]
        path = f"/schedule-snapshots/group/{quote(group, safe='')}/{week}/resolved"
        try:
            response = await self.client.get(
                self.settings.schedule_base + path,
                headers=self.headers,
            )
            response.raise_for_status()
            choices = {}
            for entry in response.json()["schedule"]["days"]:
                if entry["day"] != weekday:
                    continue
                for pair in entry["pairs"]:
                    if pair.get("dates") and date not in pair["dates"]:
                        continue
                    occurrence = pair.get("occurrenceId")
                    code = (pair.get("lessonCode") or {}).get("value")
                    if occurrence and code:
                        label = f"{pair['time'][:5]} · {pair['name']} · {pair['type']}"
                        choices[occurrence] = {
                            "code": code,
                            "occurrence_id": occurrence,
                            "week_start": week,
                            "date": date,
                            "label": label[:64],
                        }
            return sorted(choices.values(), key=lambda entry: entry["label"])
        except (httpx.HTTPError, AttributeError, KeyError, TypeError, ValueError):
            raise UserError("Розклад тимчасово недоступний. Введи код пари з сайту.") from None

    async def find_upload(self, lesson_key: str, filename: str) -> dict | None:
        # Reconcile by filename for servers that do not support the optional idempotency key.
        offset = 0
        while True:
            response = await self.client.get(
                f"{self.settings.schedule_base}/recordings",
                params={"lesson_key": lesson_key, "limit": 100, "offset": offset},
                headers=self.headers,
            )
            response.raise_for_status()
            items = response.json()
            for item in items:
                if item.get("file_name") == filename:
                    return item
            if len(items) < 100:
                return None
            offset += len(items)

    async def upload(
        self, path: Path, filename: str, fields: dict, *, idempotency_key: str | None = None
    ) -> dict:
        # Async network I/O is cancelled with the service; no detached upload thread survives shutdown.
        # httpx reads the seekable local file in bounded multipart chunks.
        headers = self.headers
        if idempotency_key is not None:
            headers["Idempotency-Key"] = idempotency_key
        try:
            with path.open("rb") as media:
                response = await self.client.post(
                    f"{self.settings.schedule_base}/recordings",
                    headers=headers,
                    data=fields,
                    files={"file": (filename, media, "video/mp4")},
                    timeout=httpx.Timeout(1800, connect=20),
                )
                if response.is_error:
                    raise RemoteError("Schedule", response.status_code)
                return response.json()
        except (httpx.HTTPError, ValueError):
            raise RemoteError("Schedule") from None

    def link(self, recording_id: str) -> str:
        return self.settings.schedule_origin + "/?" + urlencode({"recordingId": recording_id})
