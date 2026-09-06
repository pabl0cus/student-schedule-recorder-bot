"""Resolve lesson occurrences and publish their recordings."""

from __future__ import annotations

from pathlib import Path
from urllib.parse import urlencode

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
        except (httpx.HTTPError, KeyError, ValueError):
            raise UserError(
                "Не вдалося перевірити код на schedule.kpi.lat. Спробуй ще раз трохи пізніше."
            ) from None

    async def find_upload(self, lesson_key: str, filename: str) -> dict | None:
        # The existing API has no idempotency key. Reconcile a lost POST response by deterministic filename.
        offset = 0
        while True:
            response = await self.client.get(
                f"{self.settings.schedule_base}/recordings",
                params={"lesson_key": lesson_key, "limit": 100, "offset": offset},
            )
            response.raise_for_status()
            items = response.json()
            for item in items:
                if item.get("file_name") == filename:
                    return item
            if len(items) < 100:
                return None
            offset += len(items)

    async def upload(self, path: Path, filename: str, fields: dict) -> dict:
        # Async network I/O is cancelled with the service; no detached upload thread survives shutdown.
        # httpx reads the seekable local file in bounded multipart chunks.
        try:
            with path.open("rb") as media:
                response = await self.client.post(
                    f"{self.settings.schedule_base}/recordings",
                    headers=self.headers,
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
