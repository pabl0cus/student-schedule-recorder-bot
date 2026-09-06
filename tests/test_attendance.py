import json

import pytest

from kpi_recorder.attendance import MeetAttendance, participant_count


def test_leave_only_after_continuous_grace_and_reset_on_rejoin_or_unknown():
    monitor = MeetAttendance()
    assert monitor.observe(8, 0) is None
    assert monitor.observe(1, 1) is None
    assert monitor.observe(1, 120) is None
    assert monitor.observe(2, 121) is None
    assert monitor.observe(1, 122) is None
    assert monitor.observe(None, 240) is None
    assert monitor.observe(1, 241) is None
    assert monitor.observe(1, 360) is None
    assert monitor.observe(1, 361) == "everyone_left"


def test_empty_start_waits_ten_minutes_and_silent_attendees_keep_meeting_open():
    monitor = MeetAttendance()
    assert monitor.observe(1, 0) is None
    assert monitor.observe(1, 599) is None
    assert monitor.observe(1, 600) == "nobody_joined"
    for at in (601, 1300, 4000, 10000):
        assert monitor.observe(3, at) is None


@pytest.mark.parametrize("count", [2, 5])
def test_ten_minutes_of_silence_only_in_small_meetings(count):
    monitor = MeetAttendance()
    assert monitor.observe(count, 0, silent_since=0) is None
    assert monitor.observe(count, 599, silent_since=0) is None
    assert monitor.observe(count, 600, silent_since=0) == "quiet_small_meeting"


def test_large_or_unknown_meeting_does_not_end_from_silence():
    for count in (6, 50, None):
        monitor = MeetAttendance()
        assert monitor.observe(count, 0, silent_since=0) is None
        assert monitor.observe(count, 1800, silent_since=0) is None


@pytest.mark.parametrize("reset_count", [6, None])
def test_more_people_or_unknown_count_restarts_full_quiet_window(reset_count):
    monitor = MeetAttendance()
    assert monitor.observe(5, 0, silent_since=0) is None
    assert monitor.observe(reset_count, 599, silent_since=0) is None
    assert monitor.observe(5, 600, silent_since=0) is None
    assert monitor.observe(5, 1199, silent_since=0) is None
    assert monitor.observe(5, 1200, silent_since=0) == "quiet_small_meeting"


def test_brief_sound_between_worker_polls_also_restarts_quiet_window():
    monitor = MeetAttendance()
    assert monitor.observe(4, 0, silent_since=0) is None
    assert monitor.observe(4, 599, silent_since=598) is None
    assert monitor.observe(4, 600, silent_since=598) is None
    assert monitor.observe(4, 1197, silent_since=598) is None
    assert monitor.observe(4, 1198, silent_since=598) == "quiet_small_meeting"


@pytest.mark.parametrize(
    "change",
    [
        {"meeting_id": 43},
        {"observed_at": 89},
        {"observed_at": 102},
        {"in_call": False},
        {"participant_count": 0},
        {"participant_count": None},
        {"participant_count": True},
        {"participant_count": "1"},
    ],
)
def test_wrong_stale_prejoin_or_unknown_sample_cannot_end_meeting(tmp_path, change):
    sample = {"meeting_id": 42, "observed_at": 100, "in_call": True, "participant_count": 1}
    path = tmp_path / "meet-presence-42.json"
    path.write_text(json.dumps(sample))
    assert participant_count(tmp_path, 42, 95, 100) == 1
    path.write_text(json.dumps({**sample, **change}))
    assert participant_count(tmp_path, 42, 95, 100) is None


def test_previous_spawn_and_corrupt_file_are_unknown(tmp_path):
    path = tmp_path / "meet-presence-42.json"
    path.write_text(
        json.dumps({"meeting_id": 42, "observed_at": 99, "in_call": True, "participant_count": 1})
    )
    assert participant_count(tmp_path, 42, 100, 100) is None
    path.write_text('{"meeting_id":')
    assert participant_count(tmp_path, 42, 100, 100) is None
