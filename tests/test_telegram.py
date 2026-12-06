import json

import httpx
import pytest

from kpi_recorder.clients import RemoteError, Telegram
from kpi_recorder.presentation import HELP_TEXT, WELCOME_TEXT, message_payload, navigation


async def test_legacy_help_outbox_payload_retains_text_and_buttons():
    payload = {
        **message_payload(HELP_TEXT, navigation()),
        "chat_id": 123,
        "_photo_asset": "lesson_code",
    }
    payload["entities"].append({"type": "custom_emoji", "offset": 0, "length": 2, "custom_emoji_id": "1"})

    def transport(request):
        assert request.url.path.endswith("/sendMessage")
        fields = json.loads(request.content)
        assert fields["text"] == HELP_TEXT
        assert fields["chat_id"] == 123
        assert fields["entities"][0]["type"] == "bold"
        assert all(entity["type"] != "custom_emoji" for entity in fields["entities"])
        assert fields["reply_markup"]["inline_keyboard"][0][0]["callback_data"] == "nav:new"
        assert "_photo_asset" not in fields
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
        assert await Telegram("test", client).send(payload) == {"message_id": 1}
    assert payload["entities"][-1]["type"] == "custom_emoji"


async def test_server_error_does_not_retry_delivery_as_an_emoji_error():
    calls = []

    def transport(request):
        calls.append(request)
        return httpx.Response(500, json={"ok": False})

    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
        with pytest.raises(RemoteError):
            await Telegram("test", client).send({"chat_id": 123, **message_payload(WELCOME_TEXT)})
    assert len(calls) == 1


async def test_flood_response_preserves_retry_after_and_error_code():
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda _: httpx.Response(
                429,
                json={"ok": False, "error_code": 429, "parameters": {"retry_after": 120}},
            )
        )
    ) as client:
        with pytest.raises(RemoteError) as error:
            await Telegram("synthetic", client).call("getUpdates", {})
        assert error.value.status == 429 and error.value.retry_after == 120
