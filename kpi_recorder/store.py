"""Facade for bot persistence; queue policies and migrations live in persistence/."""

from __future__ import annotations

import json
import time
from pathlib import Path

from .persistence.database import atomic, open_database
from .persistence.inbox import Inbox
from .persistence.outbox import Outbox

TERMINAL = ("complete", "failed", "cancelled")
ACTIVE_STATES = (
    "queued",
    "creating",
    "create_unknown",
    "active",
    "stop_requested",
    "stopping",
    "ready",
    "uploading",
    "needs_review",
)

LESSON_ALREADY_RECORDING = "Інший користувач вже почав запис цієї пари"


def encode(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


class Store:
    """One connection owned by the service event loop; all writes remain transactional."""

    def __init__(self, path: Path):
        self.db = open_database(path)
        self.inbox = Inbox(self.db)
        self.outbox = Outbox(self.db)

    def atomic(self):
        return atomic(self.db)

    def close(self):
        self.db.close()

    def ingest(self, updates):
        self.inbox.ingest(updates)

    def offset(self):
        return self.inbox.offset()

    def next_update(self):
        return self.inbox.next_update()

    def update_done(self, update_id):
        self.inbox.done(update_id)

    def emit(self, key, chat_id, text, buttons=None):
        self.outbox.emit(key, chat_id, text, buttons)

    def pending_messages(self):
        return self.outbox.pending()

    def session(self, chat_id: int) -> dict:
        row = self.db.execute("SELECT payload FROM sessions WHERE chat_id=?", (chat_id,)).fetchone()
        return json.loads(row[0]) if row else {}

    def save_session(self, chat_id: int, session: dict):
        self.db.execute("INSERT OR REPLACE INTO sessions VALUES (?,?)", (chat_id, encode(session)))

    def preferred_group(self, user_id: int) -> str | None:
        row = self.db.execute("SELECT value FROM meta WHERE key=?", (f"schedule_group:{user_id}",)).fetchone()
        return row[0] if row else None

    def save_preferred_group(self, user_id: int, group: str):
        self.db.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (f"schedule_group:{user_id}", group))

    def lesson_busy_by_other(self, lesson: dict, user_id: int) -> bool:
        # Short codes rotate each week. Shared lessons use one permanent occurrence ID.
        def occurrence(value):
            return value.get("occurrence_id") or value.get("upload_fields", {}).get("lesson_key")

        key = occurrence(lesson)
        return bool(key) and any(
            job["user_id"] != user_id and occurrence(job.get("lesson", {})) == key
            for job in self.jobs(states=ACTIVE_STATES)
        )

    def hide_next_recording(self, user_id: int) -> bool:
        return (
            self.db.execute("SELECT 1 FROM meta WHERE key=?", (f"hide_next_recording:{user_id}",)).fetchone()
            is not None
        )

    def arm_hidden_recording(self, user_id: int):
        self.db.execute("INSERT OR IGNORE INTO meta VALUES (?, '1')", (f"hide_next_recording:{user_id}",))

    def create_recording(self, job: dict) -> dict | None:
        with self.atomic():
            if self.job(job["id"]):
                return None
            used = self.db.execute("DELETE FROM meta WHERE key=?", (f"hide_next_recording:{job['user_id']}",))
            if used.rowcount:
                job = {**job, "hide_forum": True}
                job.pop("forum_plan", None)
            self.put_job(job)
        return job

    def put_job(self, job: dict):
        now = time.time()
        self.db.execute(
            """INSERT INTO jobs(id,chat_id,user_id,state,payload,provider_id,next_attempt,created,updated)
               VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
               state=excluded.state,payload=excluded.payload,provider_id=excluded.provider_id,
               next_attempt=excluded.next_attempt,updated=excluded.updated""",
            (
                job["id"],
                job["chat_id"],
                job["user_id"],
                job["state"],
                encode(job),
                job.get("provider_id"),
                job.get("next_attempt", 0),
                now,
                now,
            ),
        )

    def job(self, job_id: str) -> dict | None:
        row = self.db.execute("SELECT payload FROM jobs WHERE id=?", (job_id,)).fetchone()
        return json.loads(row[0]) if row else None

    def provider_job(self, provider_id: str) -> dict | None:
        row = self.db.execute("SELECT payload FROM jobs WHERE provider_id=?", (provider_id,)).fetchone()
        return json.loads(row[0]) if row else None

    def jobs(
        self, *, user_id: int | None = None, states: tuple[str, ...] | None = None, limit: int | None = None
    ) -> list[dict]:
        query, args = "SELECT payload FROM jobs WHERE 1=1", []
        if user_id is not None:
            query += " AND user_id=?"
            args.append(user_id)
        if states:
            query += " AND state IN (" + ",".join("?" for _ in states) + ")"
            args.extend(states)
        query += " ORDER BY created DESC"
        if limit is not None:
            query += " LIMIT ?"
            args.append(limit)
        return [json.loads(r[0]) for r in self.db.execute(query, args)]

    def prune(self):
        cutoff = time.time() - 7 * 86400
        self.db.execute("DELETE FROM webhook_events WHERE received<?", (cutoff,))
        self.db.execute("DELETE FROM inbox WHERE done=1 AND id<?", (self.offset() - 1000,))
        self.db.execute("DELETE FROM outbox WHERE sent=1")
        failure_cutoff = time.time() - 30 * 86400
        self.db.execute("DELETE FROM inbox WHERE failed_at<?", (failure_cutoff,))
        self.db.execute("DELETE FROM outbox WHERE failed_at<?", (failure_cutoff,))
