from urllib.parse import parse_qs, urlsplit

import pytest

from kpi_recorder.parsing import UserError, bot_name, invitation, lesson_code, platform_for, with_password


@pytest.mark.parametrize(
    "text,expected",
    [
        ("8849", "8849"),
        ("#8849", "8849"),
        ("#0007", "0007"),
        ("Лекція\n#8849\nКомп'ютерна дискретна математика\nСергієнко\nМатеріали\n0 матеріалів", "8849"),
    ],
)
def test_code(text, expected):
    assert lesson_code(text) == expected


@pytest.mark.parametrize("text", ["#88490", "#8849 #5555", "123456789", "hello", "#8849abc"])
def test_bad_code(text):
    with pytest.raises(UserError):
        lesson_code(text)


@pytest.mark.parametrize(
    "url,expected",
    [
        ("https://us02web.zoom.us/j/123?pwd=abc", "zoom"),
        ("https://meet.google.com/abc-defg-hij", "meet"),
        ("https://teams.microsoft.com/l/meetup-join/19%3aabc/0?context=%7B%22Tid%22%3A%221%22%7D", "teams"),
        ("https://teams.live.com/meet/123456789?p=hello", "teams"),
        ("https://bbb.example.edu/rooms/abc/join", "bbb"),
    ],
)
def test_platform(url, expected):
    assert platform_for(url, ("bbb.example.edu",)) == expected


@pytest.mark.parametrize(
    "url",
    [
        "https://zoom.us.evil.org/j/123",
        "https://zoom.us@127.0.0.1/j/123",
        "http://zoom.us/j/123",
        "https://127.0.0.1/rooms/join",
        "https://zoom.us:123/j/123",
        "file:///etc/passwd",
        "https://evil.org/zoom.us/j/123",
        "https://meet.google.com/",
        "https://zoom.us/",
    ],
)
def test_reject_unrecognized_or_private_links(url):
    with pytest.raises(UserError):
        platform_for(url)


@pytest.mark.parametrize("label", ["Пароль:", "Passcode:", "Password:", "Код доступу:", "Пароль"])
def test_invitation_password(label):
    result = invitation(f"Join https://zoom.us/j/123456789\nMeeting ID: 123456789\n{label} abCD12")
    assert result["password"] == "abCD12"
    assert result["url"] == "https://zoom.us/j/123456789"


def test_embedded_password_and_html_escaped_query():
    result = invitation("https://zoom.us/j/123456789?pwd=a%2Bb&amp;tk=t")
    assert result["embedded_password"]
    assert with_password(result) == "https://zoom.us/j/123456789?pwd=a%2Bb&tk=t"


def test_two_meeting_links_rejected():
    with pytest.raises(UserError):
        invitation("https://zoom.us/j/123 https://meet.google.com/abc-defg-hij")


def test_unrelated_help_url_does_not_confuse_parser():
    assert invitation("https://support.zoom.us/foo https://zoom.us/j/123")["platform"] == "zoom"


def test_single_unsupported_link_explains_configured_bbb_requirement():
    with pytest.raises(UserError, match="налаштовані сервери BigBlueButton"):
        invitation("https://bbb.comsys.kpi.ua/rooms/qe8-xvo-kpm-r6p/join")


def test_kpi_bbb_invitation_requires_exact_configured_host():
    url = "https://bbb.comsys.kpi.ua/rooms/qe8-xvo-kpm-r6p/join"
    hosts = ("bbb.comsys.kpi.ua",)
    meeting = invitation(url + "\nПароль: 12345", hosts)
    assert meeting["platform"] == "bbb"
    assert meeting["password"] == "12345"
    assert with_password(meeting) == url
    with pytest.raises(UserError):
        invitation(url.replace("bbb.comsys.kpi.ua", "bbb.comsys.kpi.ua.evil.org"), hosts)


def test_ambiguous_password_is_not_guessed():
    result = invitation("https://zoom.us/j/123\nПароль: first\nPassword: second")
    assert result["password"] is None
    assert result["ambiguous_password"]


def test_zoom_separate_password_overrides_query_safely():
    result = invitation("https://zoom.us/j/123?pwd=old&tk=token\nПароль: a+b&%")
    query = parse_qs(urlsplit(with_password(result)).query)
    assert query == {"pwd": ["a+b&%"], "tk": ["token"]}


def test_teams_separate_password():
    result = invitation("https://teams.microsoft.com/meet/123456\nPasscode: Aa+12")
    assert parse_qs(urlsplit(with_password(result)).query)["p"] == ["Aa+12"]


def test_unsupported_separate_password_not_silently_ignored():
    result = invitation("https://meet.google.com/abc-defg-hij\nПароль: abc")
    with pytest.raises(UserError):
        with_password(result)


@pytest.mark.parametrize("name", ["", "x" * 101, "Foo\nBar", "test\x00name"])
def test_invalid_bot_name(name):
    with pytest.raises(UserError):
        bot_name(name)
