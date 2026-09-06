"""BBB URL signing, guest form selectors and browser admission."""

from __future__ import annotations

import asyncio
import hashlib
import os
import time
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from ...parsing import UserError

NAME_SELECTOR = 'input[name="name"], input[name="join_name"], #join_name'
PASSWORD_SELECTOR = 'input[name="access_code"], input[name="access_key"], input[type="password"]'
CONSENT_SELECTOR = (
    'input[type="checkbox"][name="recording_consent"], '
    'input[type="checkbox"][name="consent"], input[type="checkbox"]#consentCheck'
)
LISTEN_SELECTOR = '[data-test="listenOnlyBtn"], button[aria-label="Listen only"]'
AUDIO_SELECTOR = '[data-test="leaveListenOnly"], button[aria-label="Leave audio"]'
ENDED_SELECTOR = '[data-test="meetingEndedModal"], button[description="Logs you out of the meeting"]'


def join_url(url: str, name: str, password: str | None, secrets: dict[str, str]) -> str:
    parts = urlsplit(url)
    if not parts.path.rstrip("/").endswith("/api/join"):
        return url
    values = dict(parse_qsl(parts.query, keep_blank_values=True))
    secret = secrets.get(parts.hostname or "")
    if not secret:
        if not values.get("checksum") or values.get("fullName") != name:
            raise UserError(
                "Підписане BBB-посилання має інше ім’я. Надішли гостьове посилання Greenlight "
                "або попроси адміністратора налаштувати BBB API secret."
            )
        if password and password != values.get("password"):
            raise UserError("Пароль у підписаному BBB-посиланні не можна змінити без BBB API secret.")
        return url
    if not values.get("meetingID"):
        raise UserError("У BBB API-посиланні немає meetingID.")
    values.pop("checksum", None)
    values.update(
        fullName=name,
        role="VIEWER",
        redirect="true",
        **{
            "userdata-bbb_auto_join_audio": "true",
            "userdata-bbb_listen_only_mode": "true",
        },
    )
    if password:
        values["password"] = password
    query = urlencode(values)
    checksum = hashlib.sha256(("join" + query + secret).encode()).hexdigest()
    return urlunsplit(parts._replace(query=query + "&checksum=" + checksum))


async def join(page, request: dict, stop: asyncio.Event, *, secrets: dict):
    url = join_url(request["url"], request["bot_name"], request.get("password"), secrets)
    await page.goto(url, wait_until="domcontentloaded", timeout=60_000)
    deadline = time.monotonic() + 600
    submitted = False
    while time.monotonic() < deadline and not stop.is_set():
        if await page.locator(AUDIO_SELECTOR).first.is_visible():
            return
        listen = page.locator(LISTEN_SELECTOR).first
        if await listen.is_visible():
            await listen.click()
            await page.locator(AUDIO_SELECTOR).first.wait_for(timeout=60_000)
            return
        name = page.locator(os.getenv("BBB_NAME_SELECTOR") or NAME_SELECTOR).first
        if not submitted and await name.is_visible():
            await name.fill(request["bot_name"])
            password = page.locator(os.getenv("BBB_PASSWORD_SELECTOR") or PASSWORD_SELECTOR).first
            if request.get("password") and await password.is_visible():
                await password.fill(request["password"])
            consent = page.locator(CONSENT_SELECTOR)
            if await consent.count() and await consent.first.is_visible():
                await consent.first.check()
            submit = page.locator(os.getenv("BBB_SUBMIT_SELECTOR") or 'form button[type="submit"]').first
            await submit.click()
            submitted = True
        await asyncio.sleep(1)
    raise UserError("BBB: не вдалося приєднатися до аудіо за 10 хвилин або запис скасовано.")
