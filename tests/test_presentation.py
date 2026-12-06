from kpi_recorder.presentation import WELCOME_TEXT, message_payload


def entity_text(text, entity):
    raw = text.encode("utf-16-le")
    start = entity["offset"] * 2
    return raw[start : start + entity["length"] * 2].decode("utf-16-le")


def test_literal_text_and_valid_unicode_entities():
    text = (
        "🎬 Підключаю «Ім’я 👩‍💻 <b> & *текст*» до пари #1234.\n\n"
        "Після завершення завантажу відео.\n"
        "https://schedule.example.org/?recordingId=1&weekMode=manual\n"
        f"ID: {'a' * 32}"
    )
    payload = message_payload(text)
    assert payload["text"] == text
    assert "parse_mode" not in payload
    extracted = [(e["type"], entity_text(text, e)) for e in payload["entities"]]
    assert ("bold", text.splitlines()[0]) in extracted
    assert ("code", "a" * 32) in extracted
    assert ("url", "https://schedule.example.org/?recordingId=1&weekMode=manual") in extracted
    entities = payload["entities"]
    assert all(a["offset"] + a["length"] <= b["offset"] for a, b in zip(entities, entities[1:], strict=False))


def test_emojis_before_name_and_code_do_not_shift_highlights():
    text = "👤 Задай ім’я:\n\n«КПІ 🤖 бот». Пара #1234."
    payload = message_payload(text)
    extracted = [(e["type"], entity_text(text, e)) for e in payload["entities"]]
    assert ("bold", "КПІ 🤖 бот") in extracted
    assert ("code", "#1234") in extracted


def test_welcome_uses_standard_emoji_and_highlights_example_code():
    payload = message_payload(WELCOME_TEXT)
    assert payload["text"].startswith("👋 Привіт!")
    assert "🎓 BigBlueButton — DEMO" in payload["text"]
    assert all(e["type"] != "custom_emoji" for e in payload["entities"])
    assert [
        (e["type"], entity_text(payload["text"], e)) for e in payload["entities"] if e["type"] == "code"
    ] == [("code", "#1234")]
