"""Literal message text with Telegram UTF-16 entities; no user HTML parsing."""

from __future__ import annotations

import re

from .texts import HELP_TEXT, WELCOME_TEXT


def message_payload(text: str, buttons: list | None = None) -> dict:
    payload = {"text": text, "link_preview_options": {"is_disabled": True}}
    spans: list[tuple[int, int, str]] = []

    def add(start: int, end: int, kind: str):
        if start < end and not any(start < stop and end > begin for begin, stop, _ in spans):
            spans.append((start, end, kind))

    # URLs take precedence: even a title supplied by a user remains a usable link.
    for match in re.finditer(r"https://[^\s<>]+", text):
        add(*match.span(), "url")
    for match in re.finditer(r"(?m)^ID: ([a-f0-9]{32})$", text):
        add(*match.span(1), "code")
    position = 0
    lines = text.splitlines(keepends=True)
    onboarding = text.startswith(WELCOME_TEXT) or text == HELP_TEXT
    for index, line in enumerate(lines):
        content = line.rstrip("\n")
        if (index == 0 and len(lines) > 1 and len(content) <= 160) or re.match(r"^#\d{4} · ", content):
            add(position, position + len(content), "bold")
        if index == 1 and text.startswith("📚 Знайшов:"):
            add(position, position + len(content), "bold")
        if onboarding and content in ("🎓 Як почати запис?", "Підтримувані платформи:"):
            add(position, position + len(content), "bold")
        position += len(line)
    for match in re.finditer(r"#\d{4}(?!\d)", text):
        add(*match.span(), "code")
    for match in re.finditer(r"«([^«»\n]+)»", text):
        add(*match.span(1), "bold")
    if spans:
        payload["entities"] = [
            {
                "type": kind,
                "offset": len(text[:start].encode("utf-16-le")) // 2,
                "length": len(text[start:end].encode("utf-16-le")) // 2,
            }
            for start, end, kind in sorted(spans)
        ]
    if buttons:
        payload["reply_markup"] = {"inline_keyboard": buttons}
    return payload
