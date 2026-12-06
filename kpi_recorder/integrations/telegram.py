"""Telegram Bot API transport for text messages and optional MP4 attachments."""

from __future__ import annotations

import json
from pathlib import Path

import httpx

from .errors import RemoteError


class Telegram:
    def __init__(self, token: str, client: httpx.AsyncClient):
        self.base, self.client = f"https://api.telegram.org/bot{token}", client

    async def call(self, method: str, payload: dict):
        try:
            response = await self.client.post(f"{self.base}/{method}", json=payload, timeout=55)
        except httpx.HTTPError:
            raise RemoteError("Telegram") from None
        return self.result(response)

    @staticmethod
    def result(response: httpx.Response):
        try:
            data = response.json()
        except ValueError:
            raise RemoteError("Telegram", response.status_code if response.is_error else 0) from None
        if not isinstance(data, dict):
            raise RemoteError("Telegram", response.status_code if response.is_error else 0)
        if response.is_error or not data.get("ok"):
            parameters = data.get("parameters")
            retry_after = parameters.get("retry_after") if isinstance(parameters, dict) else None
            if type(retry_after) is not int or retry_after < 0:
                retry_after = None
            status = data.get("error_code")
            raise RemoteError(
                "Telegram", status if type(status) is int else response.status_code, retry_after=retry_after
            )
        return data["result"]

    async def send(self, payload: dict):
        outgoing = dict(payload)
        # Older outbox rows may still reference the retired help image and custom emoji.
        outgoing.pop("_photo_asset", None)
        if "entities" in outgoing:
            outgoing["entities"] = [
                entity for entity in outgoing["entities"] if entity["type"] != "custom_emoji"
            ]
        return await self.call("sendMessage", outgoing)

    async def send_video(self, payload: dict, path: Path):
        caption = payload["text"]
        if len(caption.encode("utf-16-le")) // 2 > 1024:
            return await self.send(payload)
        data = {
            "chat_id": str(payload["chat_id"]),
            "message_thread_id": str(payload["message_thread_id"]),
            "protect_content": "true",
            "supports_streaming": "true",
            "caption": caption,
            "caption_entities": json.dumps(payload.get("entities", [])),
        }
        try:
            with path.open("rb") as video:
                response = await self.client.post(
                    f"{self.base}/sendVideo",
                    data=data,
                    files={"video": ("recording.mp4", video, "video/mp4")},
                    timeout=180,
                )
        except FileNotFoundError:
            return await self.send(payload)
        except httpx.HTTPError:
            raise RemoteError("Telegram") from None
        if response.status_code == 413:
            return await self.send(payload)
        return self.result(response)

    async def updates(self, offset: int):
        return await self.call(
            "getUpdates",
            {
                "offset": offset,
                "timeout": 40,
                "allowed_updates": ["message", "callback_query"],
            },
        )
