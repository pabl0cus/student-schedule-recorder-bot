import asyncio
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from kpi_recorder.parsing import UserError
from kpi_recorder.workers.bbb import browser
from kpi_recorder.workers.bbb.recorder import Recorder

REQUEST = {
    "url": "https://bbb.example.edu/rooms/test/join",
    "bot_name": "Бот запису занять",
    "password": None,
    "max_seconds": 30,
}


def control(count=0):
    result = Mock()
    result.first = result
    result.filter.return_value = result
    result.count = AsyncMock(return_value=count)
    result.click = AsyncMock()
    result.fill = AsyncMock()
    result.check = AsyncMock()
    result.is_enabled = AsyncMock(return_value=True)
    return result


def page_with(controls):
    page = Mock()
    page.goto = AsyncMock(return_value=SimpleNamespace(status=200))
    page.evaluate = AsyncMock()
    page.is_closed.return_value = False
    page.locator.side_effect = lambda selector: controls.setdefault(selector, control())
    return page


async def test_connected_audio_does_not_need_legacy_button():
    audio = control(1)
    page = page_with({browser.AUDIO_SELECTOR: audio})
    progress = {}
    await browser.join(page, REQUEST, asyncio.Event(), secrets={}, progress=progress)
    assert '[data-test="audioDropdownMenu"]' in browser.AUDIO_SELECTOR
    audio.filter.assert_called_with(visible=True)
    assert progress["stage"] == "audio_connected"


async def test_listen_only_waits_for_connected_audio():
    audio, listen = control(), control(1)

    async def connect():
        listen.count.return_value = 0
        audio.count.return_value = 1

    listen.click.side_effect = connect
    page = page_with({browser.AUDIO_SELECTOR: audio, browser.LISTEN_SELECTOR: listen})
    await asyncio.wait_for(browser.join(page, REQUEST, asyncio.Event(), secrets={}), 3)
    listen.click.assert_awaited_once()


async def test_audio_can_be_opened_when_auto_join_is_disabled():
    audio, listen, opener = control(), control(), control(1)

    async def open_audio():
        opener.count.return_value = 0
        listen.count.return_value = 1

    async def connect():
        listen.count.return_value = 0
        audio.count.return_value = 1

    opener.click.side_effect = open_audio
    listen.click.side_effect = connect
    page = page_with(
        {
            browser.AUDIO_SELECTOR: audio,
            browser.LISTEN_SELECTOR: listen,
            browser.JOIN_AUDIO_SELECTOR: opener,
        }
    )
    await asyncio.wait_for(browser.join(page, REQUEST, asyncio.Event(), secrets={}), 4)
    opener.click.assert_awaited_once()
    listen.click.assert_awaited_once()


async def test_stop_during_audio_connection_is_prompt():
    stop = asyncio.Event()
    listen = control(1)
    listen.click.side_effect = stop.set
    page = page_with({browser.LISTEN_SELECTOR: listen})
    with pytest.raises(UserError, match="скасовано"):
        await asyncio.wait_for(browser.join(page, REQUEST, stop, secrets={}), 0.5)


async def test_audio_timeout_is_specific_and_does_not_start_capture(monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(browser, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    listen = control(1)

    async def connect():
        clock[0] += 61

    # Expire immediately after the one poll, without a real minute-long test.
    real_wait = asyncio.wait_for

    async def poll(awaitable, timeout):
        clock[0] += 61
        return await real_wait(awaitable, timeout=0.001)

    monkeypatch.setattr(browser.asyncio, "wait_for", poll)
    listen.click.side_effect = connect
    page = page_with({browser.LISTEN_SELECTOR: listen})
    with pytest.raises(UserError, match="аудіо не підключилося"):
        await browser.join(page, REQUEST, asyncio.Event(), secrets={})


async def test_failed_page_and_pre_cancelled_job_do_not_submit():
    page = page_with({})
    page.goto.return_value.status = 403
    with pytest.raises(UserError, match="HTTP 403"):
        await browser.join(page, REQUEST, asyncio.Event(), secrets={})
    page.locator.assert_not_called()
    page.goto.reset_mock()
    stop = asyncio.Event()
    stop.set()
    with pytest.raises(UserError, match="скасовано"):
        await browser.join(page, REQUEST, stop, secrets={})
    page.goto.assert_not_awaited()


async def test_only_welcome_dialog_is_dismissed():
    welcome = control(1)
    page = page_with({browser.WELCOME_CLOSE_SELECTOR: welcome})
    await browser.prepare_capture(page)
    welcome.click.assert_awaited_once()
    page.locator.assert_called_once_with(browser.WELCOME_CLOSE_SELECTOR)
    page.evaluate.assert_awaited_once()
    assert "requestFullscreen" in page.evaluate.call_args.args[0]


async def test_browser_failure_logs_stage_without_credentials(tmp_path, monkeypatch, caplog):
    api = Mock()
    playwright = SimpleNamespace(
        chromium=SimpleNamespace(
            launch_persistent_context=AsyncMock(
                side_effect=RuntimeError("https://secret.example/join?password=example-password")
            )
        )
    )
    api.async_playwright.return_value = AsyncMock()
    api.async_playwright.return_value.__aenter__.return_value = playwright
    monkeypatch.setitem(sys.modules, "playwright", Mock())
    monkeypatch.setitem(sys.modules, "playwright.async_api", api)
    recorder = Recorder(tmp_path, ("bbb.example.edu",), {})
    job = {"id": "d" * 32, "state": "queued", "request": dict(REQUEST)}
    recorder.save(job)
    await recorder.record(job)
    result = recorder.read(job["id"])
    assert result["state"] == "failed"
    assert result["failure_stage"] == "launch_browser"
    assert "stage=launch_browser exception=RuntimeError" in caplog.text
    assert "example-password" not in caplog.text
    assert "secret.example" not in caplog.text
    assert "request" not in result


async def test_required_consent_prevents_guest_submission():
    name, consent, submit = control(1), control(1), control(1)
    page = page_with(
        {
            browser.NAME_SELECTOR: name,
            browser.CONSENT_SELECTOR: consent,
            'form button[type="submit"]': submit,
        }
    )
    with pytest.raises(UserError, match="вимагає згоди"):
        await browser.join(page, REQUEST, asyncio.Event(), secrets={})
    consent.check.assert_not_awaited()
    submit.click.assert_not_awaited()


async def test_bbb_never_reports_healthy_without_a_working_browser(tmp_path, monkeypatch):
    from contextlib import asynccontextmanager

    from kpi_recorder.workers.bbb import api

    monkeypatch.setenv("BBB_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("BBB_ALLOWED_HOSTS", "bbb.example.org")
    monkeypatch.setenv("BBB_WORKER_TOKEN", "test-worker")
    monkeypatch.setattr(api, "validate_environment", lambda: None)

    @asynccontextmanager
    async def blocked_browser():
        raise RuntimeError("Desktop sandbox error")
        yield

    monkeypatch.setattr(api, "browser_context", blocked_browser)
    app = api.create_app()
    with pytest.raises(RuntimeError, match="working Chromium sandbox and display"):
        async with app.router.lifespan_context(app):
            pass
