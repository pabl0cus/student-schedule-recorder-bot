"""Idempotent clients for our private Vexa and BBB worker APIs."""

from __future__ import annotations

import httpx

from ..config import Settings
from .errors import RemoteError


class Worker:
    kind = "bbb"

    def __init__(self, settings: Settings, client: httpx.AsyncClient, *, base: str | None = None):
        self.settings, self.client = settings, client
        self.base = base if base is not None else getattr(settings, self.kind + "_base")
        self.token = getattr(settings, self.kind + "_token")

    async def request(self, method: str, path: str, **kwargs):
        try:
            response = await self.client.request(
                method,
                self.base + path,
                headers={"Authorization": "Bearer " + self.token},
                **kwargs,
            )
            if response.is_error:
                raise RemoteError(self.kind, response.status_code)
            return response.json()
        except (httpx.HTTPError, ValueError):
            raise RemoteError(self.kind) from None

    async def create(self, job: dict) -> dict:
        return await self.request(
            "PUT",
            f"/jobs/{job['id']}",
            json={
                "url": job["meeting"]["url"],
                "password": job["meeting"].get("password"),
                "bot_name": job["bot_name"],
                "max_seconds": self.settings.max_recording_seconds,
            },
        )

    async def retrieve(self, provider_id: str) -> dict:
        return await self.request("GET", f"/jobs/{provider_id}")

    async def stop(self, provider_id: str):
        await self.request("POST", f"/jobs/{provider_id}/stop")

    async def recordings(self, provider_id: str) -> list[dict]:
        return [{"id": provider_id, "url": f"{self.base}/jobs/{provider_id}/media", "worker": self.kind}]


class BBB(Worker):
    kind = "bbb"


class Vexa(Worker):
    kind = "vexa"
