"""Google Meet's explicit participant total, never an inference from silence/tiles."""

import json
from dataclasses import dataclass
from pathlib import Path


def participant_count(folder: Path, meeting_id: int, spawned_at: float, now: float) -> int | None:
    try:
        data = json.loads((folder / f"meet-presence-{meeting_id}.json").read_text())
        count = data.get("participant_count")
        observed = data.get("observed_at")
        if (
            data.get("meeting_id") == meeting_id
            and data.get("in_call") is True
            and type(count) is int
            and 1 <= count <= 10000
            and type(observed) in (int, float)
            and max(spawned_at, now - 10) <= observed <= now + 1
        ):
            return count
    except (OSError, ValueError, AttributeError):
        pass
    return None


@dataclass
class MeetAttendance:
    grace_seconds: float = 120
    empty_start_seconds: float = 600
    others_seen: bool = False
    alone_since: float | None = None
    quiet_seconds: float = 600
    quiet_since: float | None = None

    def observe(self, count: int | None, now: float, silent_since: float | None = None) -> str | None:
        if count is not None and 1 <= count <= 5 and silent_since is not None and silent_since <= now:
            self.quiet_since = max(self.quiet_since if self.quiet_since is not None else now, silent_since)
        else:
            self.quiet_since = None
        if count is None or count < 1:
            self.alone_since = None
        elif count > 1:
            self.others_seen = True
            self.alone_since = None
        else:
            if self.alone_since is None:
                self.alone_since = now
            timeout = self.grace_seconds if self.others_seen else self.empty_start_seconds
            if now - self.alone_since >= timeout:
                return "everyone_left" if self.others_seen else "nobody_joined"
        if self.quiet_since is not None and now - self.quiet_since >= self.quiet_seconds:
            return "quiet_small_meeting"
        return None
