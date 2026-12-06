"""Telegram Bot API JSON transport."""

from __future__ import annotations

import httpx

from .errors import RemoteError


class Telegram:
    def __init__(self, token: str, client: httpx.AsyncClient):
        self.base, self.client = f"https://api.telegram.org/bot{token}", client

    async def call(self, method: str, payload: dict):
        try:
            response = await self.client.post(f"{self.base}/{method}", json=payload, timeout=55)
            data = response.json()
            if response.is_error or not data.get("ok"):
                retry_after = (data.get("parameters") or {}).get("retry_after")
                if type(retry_after) is not int or retry_after < 0:
                    retry_after = None
                raise RemoteError(
                    "Telegram", data.get("error_code") or response.status_code, retry_after=retry_after
                )
            return data["result"]
        except (httpx.HTTPError, ValueError):
            raise RemoteError("Telegram") from None

    async def send(self, payload: dict):
        outgoing = dict(payload)
        # Older outbox rows may still reference the retired help image and custom emoji.
        outgoing.pop("_photo_asset", None)
        if "entities" in outgoing:
            outgoing["entities"] = [
                entity for entity in outgoing["entities"] if entity["type"] != "custom_emoji"
            ]
        return await self.call("sendMessage", outgoing)

    async def updates(self, offset: int):
        return await self.call(
            "getUpdates",
            {
                "offset": offset,
                "timeout": 40,
                "allowed_updates": ["message", "callback_query"],
            },
        )
