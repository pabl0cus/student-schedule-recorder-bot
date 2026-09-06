import json
from email import policy
from email.parser import BytesParser

import httpx
import pytest

from kpi_recorder.clients import RemoteError, Telegram
from kpi_recorder.presentation import HELP_TEXT, PHOTO_ASSETS, WELCOME_TEXT, message_payload, navigation


def multipart(request):
    message = BytesParser(policy=policy.default).parsebytes(
        b"Content-Type: " + request.headers["Content-Type"].encode() + b"\r\n\r\n" + request.content
    )
    return {
        part.get_param("name", header="content-disposition"): part.get_payload(decode=True)
        for part in message.iter_parts()
    }


async def test_help_photo_upload_contains_caption_buttons_and_original_image():
    payload = {
        **message_payload(HELP_TEXT, navigation()),
        "chat_id": 123,
        "_photo_asset": "lesson_code",
    }
    seen = []

    def transport(request):
        seen.append(request)
        assert request.url.path.endswith("/sendPhoto")
        fields = multipart(request)
        assert fields["photo"] == PHOTO_ASSETS["lesson_code"].read_bytes()
        assert fields["photo"].startswith(b"\x89PNG\r\n\x1a\n")
        assert fields["caption"].decode() == HELP_TEXT
        assert fields["chat_id"] == b"123"
        assert json.loads(fields["caption_entities"])[0]["type"] == "bold"
        assert json.loads(fields["reply_markup"])["inline_keyboard"][0][0]["callback_data"] == "nav:new"
        assert "_photo_asset" not in fields and "link_preview_options" not in fields and "text" not in fields
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
        assert await Telegram("test", client).send(payload) == {"message_id": 1}
    assert len(seen) == 1
    assert payload["text"] == HELP_TEXT


@pytest.mark.parametrize("photo", [False, True])
async def test_rejected_custom_emoji_falls_back_without_losing_text_or_photo(photo):
    payload = {**message_payload(HELP_TEXT if photo else WELCOME_TEXT), "chat_id": 123}
    if photo:
        payload["_photo_asset"] = "lesson_code"
    seen = []

    def transport(request):
        if photo:
            fields = multipart(request)
            entities = json.loads(fields["caption_entities"])
            assert fields["caption"].decode() == payload["text"]
            assert fields["photo"] == PHOTO_ASSETS["lesson_code"].read_bytes()
        else:
            fields = json.loads(request.content)
            entities = fields["entities"]
            assert fields["text"] == payload["text"]
        seen.append(entities)
        if len(seen) == 1:
            return httpx.Response(400, json={"ok": False, "description": "Custom emoji are not allowed"})
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 2}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
        assert await Telegram("test", client).send(payload) == {"message_id": 2}
    assert len(seen) == 2
    assert any(e["type"] == "custom_emoji" for e in seen[0])
    assert not any(e["type"] == "custom_emoji" for e in seen[1])
    assert any(e["type"] == "bold" for e in seen[1])
    assert any(e["type"] == "custom_emoji" for e in payload["entities"])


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
