from __future__ import annotations

import html
import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

URL_RE = re.compile(r"https://[^\s<>\"\u200b]+", re.I)
PASSWORD_RE = re.compile(
    r"(?:пароль(?:\s+(?:до|для|конференц\S*|зустріч\S*))?|passcode|password|код\s+доступ[уа])"
    r"\s*[:=：\-]?\s*([^\s<>]+)",
    re.I,
)
PLATFORMS = {
    "zoom": "Zoom",
    "teams": "Microsoft Teams",
    "meet": "Google Meet",
    "bbb": "BigBlueButton",
}


class UserError(Exception):
    """A safe, user-facing error; never include a token or invitation in it."""


def lesson_code(text: str) -> str:
    stripped = text.strip()
    if re.fullmatch(r"#?[0-9]{4}", stripped):
        return stripped.lstrip("#")
    codes = set(re.findall(r"(?<!\w)#([0-9]{4})(?!\w)", text))
    if len(codes) != 1:
        raise UserError("Надішли один код пари, наприклад #1234, або скопіюй її картку з розкладу.")
    return codes.pop()


def host_matches(host: str, domain: str) -> bool:
    return host == domain or host.endswith("." + domain)


def platform_for(url: str, bbb_hosts: tuple[str, ...] = ()) -> str:
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        if parts.scheme != "https" or parts.username or parts.password or parts.port not in (None, 443):
            raise ValueError
    except ValueError:
        raise UserError("Потрібне коректне HTTPS-посилання на конференцію.") from None
    if host_matches(host, "zoom.us") and re.search(r"/(?:j|wc|my|s)/", parts.path):
        return "zoom"
    if host in ("teams.microsoft.com", "teams.live.com", "teams.cloud.microsoft") and (
        "/meet/" in parts.path or "/meetup-join/" in parts.path or "/light-meetings/" in parts.path
    ):
        return "teams"
    if host == "meet.google.com" and re.fullmatch(r"/[a-z]{3}-[a-z]{4}-[a-z]{3}/?", parts.path):
        return "meet"
    if host in bbb_hosts and parts.path != "/":
        return "bbb"
    raise UserError(
        "Не впізнав посилання на конференцію. Підтримуються Zoom, Teams, Google Meet "
        "та налаштовані сервери BigBlueButton. Надішли пряме посилання для входу."
    )


def invitation(text: str, bbb_hosts: tuple[str, ...] = ()) -> dict:
    urls = list(dict.fromkeys(html.unescape(x).rstrip(".,;!)]}»") for x in URL_RE.findall(text)))
    valid = []
    for url in urls:
        try:
            valid.append((url, platform_for(url, bbb_hosts)))
        except UserError:
            if len(urls) == 1:
                raise
            continue
    if len(valid) != 1:
        raise UserError(
            "Надішли одне пряме HTTPS-посилання на підтримувану конференцію разом із паролем, якщо він є."
        )
    url, platform = valid[0]
    without_urls = URL_RE.sub(" ", text)
    candidates = list(dict.fromkeys(m.strip("\"'«».,;") for m in PASSWORD_RE.findall(without_urls)))
    if len(candidates) > 1:
        password = None  # Ask explicitly; never guess among conflicting codes.
    else:
        password = candidates[0] if candidates else None
    query = dict(parse_qsl(urlsplit(url).query))
    embedded = any(query.get(key) for key in ("pwd", "password", "passcode", "p"))
    return {
        "url": url,
        "platform": platform,
        "password": password,
        "embedded_password": embedded,
        "ambiguous_password": len(candidates) > 1,
    }


def parse_password(text: str) -> str:
    matches = PASSWORD_RE.findall(text.strip())
    value = matches[0] if len(matches) == 1 else text.strip()
    if not 1 <= len(value) <= 128 or any(ord(c) < 32 for c in value):
        raise UserError("Надішли лише пароль одним рядком, до 128 символів.")
    if URL_RE.search(value):
        raise UserError("Тут потрібен пароль, а не посилання.")
    return value


def with_password(meeting: dict) -> str:
    url, password, platform = meeting["url"], meeting.get("password"), meeting["platform"]
    if not password:
        return url  # Preserve signed/embedded links byte for byte.
    parts = urlsplit(url)
    if platform == "zoom":
        key = "pwd"
    elif platform == "teams" and "/meet/" in parts.path:
        key = "p"
    elif platform == "bbb":
        return url  # BBB worker fills Greenlight or creates a signed API join URL.
    elif platform == "teams":
        raise UserError(
            "Для окремого пароля Teams потрібне посилання виду https://teams.microsoft.com/meet/… ."
        )
    else:
        raise UserError(
            f"Окремий пароль для {PLATFORMS[platform]} цим адаптером не підтримується. "
            "Використай посилання з вбудованим доступом або конференцію без окремого пароля."
        )
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k != key]
    query.append((key, password))
    return urlunsplit(parts._replace(query=urlencode(query)))


def bot_name(text: str) -> str:
    value = text.strip()
    if not 1 <= len(value) <= 100 or any(ord(c) < 32 for c in value):
        raise UserError("Ім’я має містити від 1 до 100 символів одним рядком.")
    return value
