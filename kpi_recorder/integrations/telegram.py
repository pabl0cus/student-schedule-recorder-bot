"""Telegram JSON and photo transport, including custom emoji fallback."""

from __future__ import annotations

import json

import httpx

from ..presentation import PHOTO_ASSETS
from .errors import RemoteError


class Telegram:
    def __init__(self, token: str, client: httpx.AsyncClient):
        self.base, self.client = f"https://api.telegram.org/bot{token}", client

    async def call(self, method: str, payload: dict, *, files: dict | None = None):
        try:
            if files:
                fields = {
                    key: json.dumps(value, ensure_ascii=False)
                    if isinstance(value, (dict, list, bool))
                    else str(value)
                    for key, value in payload.items()
                    if value is not None
                }
                response = await self.client.post(
                    f"{self.base}/{method}", data=fields, files=files, timeout=55
                )
            else:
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
        try:
            return await self._send_once(payload)
        except RemoteError as exc:
            entities = payload.get("entities", [])
            if exc.status != 400 or not any(entity["type"] == "custom_emoji" for entity in entities):
                raise
            # An explicit rejection is safe to retry. Preserve the supplied fallback emoji and all text.
            fallback = {**payload, "entities": [e for e in entities if e["type"] != "custom_emoji"]}
            return await self._send_once(fallback)

    async def _send_once(self, payload: dict):
        outgoing = dict(payload)
        asset = outgoing.pop("_photo_asset", None)
        if asset is None:
            return await self.call("sendMessage", outgoing)
        if asset not in PHOTO_ASSETS:
            raise RemoteError("Telegram", 400)
        outgoing["caption"] = outgoing.pop("text")
        if "entities" in outgoing:
            outgoing["caption_entities"] = outgoing.pop("entities")
        outgoing.pop("link_preview_options", None)
        with PHOTO_ASSETS[asset].open("rb") as photo:
            return await self.call(
                "sendPhoto", outgoing, files={"photo": ("lesson-code.png", photo, "image/png")}
            )

    async def updates(self, offset: int):
        return await self.call(
            "getUpdates",
            {
                "offset": offset,
                "timeout": 40,
                "allowed_updates": ["message", "callback_query"],
            },
        )
