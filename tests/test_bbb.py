import hashlib
from urllib.parse import parse_qs, urlsplit

import pytest

from kpi_recorder.bbb_worker import join_url
from kpi_recorder.parsing import UserError


def test_signed_bbb_join_name_password_and_checksum():
    result = join_url(
        "https://bbb.example.edu/bigbluebutton/api/join?meetingID=abc&fullName=old&checksum=old",
        "Бот запису занять",
        "pass+word",
        {"bbb.example.edu": "shared-secret"},
    )
    query = urlsplit(result).query
    params = parse_qs(query)
    assert params["fullName"] == ["Бот запису занять"]
    assert params["password"] == ["pass+word"]
    assert params["role"] == ["VIEWER"]
    unsigned = query.rsplit("&checksum=", 1)[0]
    assert params["checksum"] == [hashlib.sha256(("join" + unsigned + "shared-secret").encode()).hexdigest()]


def test_signed_link_not_corrupted_without_server_secret():
    url = "https://bbb.example.edu/bigbluebutton/api/join?meetingID=abc&fullName=Test&checksum=123"
    assert join_url(url, "Test", None, {}) == url
    with pytest.raises(UserError):
        join_url(url, "Other", None, {})
    with pytest.raises(UserError):
        join_url(url, "Test", "new-password", {})


def test_greenlight_link_uses_ui_name_entry():
    url = "https://bbb.example.edu/rooms/abc/join"
    assert join_url(url, "Бот запису занять", "123", {}) == url
