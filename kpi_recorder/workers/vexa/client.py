"""Vexa API transport, idempotent plan lookup and local credential provisioning."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from urllib.parse import quote

import httpx

from ...integrations.errors import RemoteError
from .constants import LIVE


class VexaAPI:
    def __init__(self, client: httpx.AsyncClient, key: str, base="http://127.0.0.1:8056"):
        self.client, self.key, self.base = client, key, base

    async def request(self, method, path, **kwargs):
        try:
            response = await self.client.request(
                method, self.base + path, headers={"X-API-Key": self.key}, timeout=40, **kwargs
            )
            if response.is_error:
                raise RemoteError("Vexa", response.status_code)
            return response.json() if response.content else {}
        except (httpx.HTTPError, ValueError):
            raise RemoteError("Vexa") from None

    async def find_plan(self, job_id):
        offset = 0
        while True:
            data = await self.request("GET", "/meetings", params={"limit": 100, "offset": offset})
            rows = data["meetings"]
            for row in rows:
                if row.get("title") == "kpi-job-" + job_id:
                    return row
            if len(rows) < 100:
                return None
            offset += len(rows)

    async def stop(self, meeting):
        if meeting["status"] in ("idle", "scheduled"):
            await self.request("DELETE", f"/meetings/{meeting['id']}")
        elif meeting["status"] in LIVE:
            native = quote(meeting["native_meeting_id"], safe="")
            await self.request("DELETE", f"/bots/{meeting['platform']}/{native}")


async def provision_key(client: httpx.AsyncClient, folder: Path) -> str:
    """Mint an internal key in our own instance, once. Never log credentials."""
    path = folder / "vexa-api.key"
    admin = os.environ["ADMIN_API_TOKEN"]
    headers = {"X-Admin-API-Key": admin}
    base = "http://127.0.0.1:8001"
    for _ in range(90):
        try:
            response = await client.get(base + "/health", timeout=3)
            if response.is_success:
                break
        except httpx.HTTPError:
            pass
        await asyncio.sleep(2)
    response = await client.put(
        base + "/internal/settings/diagnostics",
        headers={"X-Internal-Secret": os.environ["INTERNAL_API_SECRET"]},
        json={"capture_signal": "false"},
    )
    response.raise_for_status()
    if path.exists():
        return path.read_text().strip()
    response = await client.get(base + "/admin/users/email/kpi-recorder@example.org", headers=headers)
    if response.status_code == 404:
        response = await client.post(
            base + "/admin/users",
            headers=headers,
            json={"email": "kpi-recorder@example.org", "name": "KPI recorder"},
        )
    response.raise_for_status()
    uid = response.json()["id"]
    response = await client.post(base + f"/admin/users/{uid}/tokens?scopes=bot,tx", headers=headers)
    response.raise_for_status()
    key = response.json()["token"]
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as output:
        output.write(key)
    return key
