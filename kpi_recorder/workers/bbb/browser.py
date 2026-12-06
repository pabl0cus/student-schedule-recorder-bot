"""BBB URL signing, guest form selectors and browser admission."""

from __future__ import annotations

import asyncio
import hashlib
import os
import tempfile
import time
from contextlib import asynccontextmanager
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from ...parsing import UserError

NAME_SELECTOR = 'input[name="name"], input[name="join_name"], #join_name'
PASSWORD_SELECTOR = 'input[name="access_code"], input[name="access_key"], input[type="password"]'
CONSENT_SELECTOR = (
    'input[type="checkbox"][name="recording_consent"], '
    'input[type="checkbox"][name="consent"], input[type="checkbox"]#consentCheck'
)
LISTEN_SELECTOR = '[data-test="listenOnlyBtn"], button[aria-label="Listen only"]'
JOIN_AUDIO_SELECTOR = '[data-test="joinAudio"]'
# BBB 3's transparent listen-only mode renders an audio device dropdown, not
# the legacy leaveListenOnly button. Both controls exist only after admission
# to audio; a closed modal or the presence of an <audio> tag is not proof.
AUDIO_SELECTOR = (
    '[data-test="leaveListenOnly"], [data-test="audioDropdownMenu"], button[aria-label="Leave audio"]'
)
ENDED_SELECTOR = '[data-test="meetingEndedModal"], button[description="Logs you out of the meeting"]'
WELCOME_CLOSE_SELECTOR = '[data-test="closeModal"][aria-label="Close Session Details"]'


@asynccontextmanager
async def browser_context():
    from playwright.async_api import async_playwright

    # App mode omits the address bar so capture cannot include a BBB session URL.
    with tempfile.TemporaryDirectory(prefix="bbb-browser-") as profile:
        async with async_playwright() as playwright:
            context = await playwright.chromium.launch_persistent_context(
                profile,
                headless=False,
                chromium_sandbox=True,
                no_viewport=True,
                locale="en-US",
                service_workers="block",
                args=["--app=about:blank", "--kiosk", "--window-position=0,0", "--window-size=1280,720"],
            )
            try:
                yield context
            finally:
                await context.close()


async def prepare_capture(page):
    # The welcome dialog can remain open after audio joins and cover the slides.
    # Never dismiss arbitrary modals (audio errors or admission prompts).
    welcome = page.locator(WELCOME_CLOSE_SELECTOR).filter(visible=True).first
    if await welcome.count():
        await welcome.click()
    # --kiosk alone does not cover new Playwright context windows. Hide browser
    # chrome before X11 capture, especially the address bar's BBB session token.
    await page.evaluate("""async () => {
        if (!document.fullscreenElement) await document.documentElement.requestFullscreen();
        if (!document.fullscreenElement) throw new Error('Fullscreen unavailable');
        if (outerHeight - innerHeight > 2 || outerWidth - innerWidth > 2)
            throw new Error('Browser chrome is still visible');
    }""")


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


async def join(page, request: dict, stop: asyncio.Event, *, secrets: dict, progress: dict | None = None):
    progress = progress if progress is not None else {}
    progress["stage"] = "open_page"
    if stop.is_set():
        raise UserError("BBB: підключення скасовано.")
    url = join_url(request["url"], request["bot_name"], request.get("password"), secrets)
    response = await page.goto(url, wait_until="domcontentloaded", timeout=60_000)
    if response and response.status >= 400:
        raise UserError(f"BBB: сторінка входу недоступна (HTTP {response.status}). Спробуй пізніше.")
    page.set_default_timeout(10_000)
    deadline = time.monotonic() + 600
    submitted = False
    audio_opened = False
    audio_deadline = None
    progress["stage"] = "guest_form"

    def visible(selector):
        # Some BBB layouts keep a hidden duplicate control mounted first.
        return page.locator(selector).filter(visible=True).first

    while time.monotonic() < deadline and not stop.is_set():
        if page.is_closed():
            raise UserError("BBB: вікно конференції закрилося до початку запису.")
        if await visible(ENDED_SELECTOR).count():
            raise UserError("BBB: конференцію завершено або бот не отримав допуск.")
        if await visible(AUDIO_SELECTOR).count():
            progress["stage"] = "audio_connected"
            return
        if audio_deadline and time.monotonic() >= audio_deadline:
            raise UserError(
                "BBB: бот увійшов у кімнату, але аудіо не підключилося за хвилину. "
                "Запис без звуку не починався. Спробуй ще раз."
            )
        listen = visible(LISTEN_SELECTOR)
        if audio_deadline is None and await listen.count() and await listen.is_enabled():
            progress["stage"] = "connect_audio"
            await listen.click()
            audio_deadline = time.monotonic() + 60
        audio_button = visible(JOIN_AUDIO_SELECTOR)
        if (
            not audio_opened
            and audio_deadline is None
            and await audio_button.count()
            and await audio_button.is_enabled()
        ):
            progress["stage"] = "open_audio"
            await audio_button.click()
            audio_opened = True
        name = visible(os.getenv("BBB_NAME_SELECTOR") or NAME_SELECTOR)
        if not submitted and await name.count():
            progress["stage"] = "guest_form"
            await name.fill(request["bot_name"])
            password = visible(os.getenv("BBB_PASSWORD_SELECTOR") or PASSWORD_SELECTOR)
            if request.get("password") and await password.count():
                await password.fill(request["password"])
            consent = visible(CONSENT_SELECTOR)
            if await consent.count():
                raise UserError(
                    "BBB: форма входу вимагає згоди. Узгодь запис і спосіб входу з організатором."
                )
            submit = visible(os.getenv("BBB_SUBMIT_SELECTOR") or 'form button[type="submit"]')
            progress["stage"] = "submit_guest"
            await submit.click()
            submitted = True
            progress["stage"] = "await_admission"
        try:
            await asyncio.wait_for(stop.wait(), timeout=1)
        except TimeoutError:
            pass
    if stop.is_set():
        raise UserError("BBB: підключення скасовано.")
    raise UserError("BBB: за 10 хвилин не отримано допуск до кімнати й аудіо. Перевір, чи почалася пара.")
