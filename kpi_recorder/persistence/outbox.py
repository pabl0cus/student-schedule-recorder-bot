"""Messages have distinct delivered, pending and failed outcomes."""

import json
import time

from ..bot.chunks import split_payload
from ..presentation import message_payload
from .database import atomic


class Outbox:
    def __init__(self, db):
        self.db = db

    def emit(self, key, chat_id, text, buttons=None, *, thread_id=0, forum_job=None, attachment=None):
        payload = message_payload(text, buttons)
        if thread_id:
            payload.update(message_thread_id=thread_id, protect_content=True)
        parts = split_payload(payload, 4096)
        with atomic(self.db):
            for index, part in enumerate(parts):
                part_id = key if index == 0 else f"{key}:part:{index}"
                self.db.execute(
                    """INSERT OR IGNORE INTO outbox(id,chat_id,payload,thread_id,forum_job,attachment)
                       VALUES (?,?,?,?,?,?)""",
                    (
                        part_id,
                        chat_id,
                        json.dumps(part, ensure_ascii=False, separators=(",", ":")),
                        thread_id,
                        forum_job,
                        attachment if len(parts) == 1 else None,
                    ),
                )

    def pending(self):
        pause = self.db.execute("SELECT value FROM meta WHERE key='telegram_delivery_not_before'").fetchone()
        if pause and float(pause[0]) > time.time():
            return []
        return self.db.execute(
            "SELECT o.* FROM outbox o WHERE o.sent=0 AND o.failed_at IS NULL AND o.next_attempt<=? "
            "AND NOT EXISTS (SELECT 1 FROM outbox earlier WHERE earlier.rowid<o.rowid AND earlier.sent=0 "
            "AND earlier.failed_at IS NULL AND earlier.chat_id=o.chat_id AND earlier.thread_id=o.thread_id) "
            "ORDER BY o.rowid LIMIT 20",
            (time.time(),),
        ).fetchall()

    def start_dispatch(self, key):
        self.db.execute("UPDATE outbox SET dispatch_started=1 WHERE id=?", (key,))

    def live_attachments(self):
        return {
            row[0]
            for row in self.db.execute(
                "SELECT attachment FROM outbox WHERE attachment IS NOT NULL AND sent=0 AND failed_at IS NULL"
            )
        }

    def delivered(self, key):
        self.db.execute("UPDATE outbox SET sent=1,last_error=NULL WHERE id=?", (key,))

    def failed(self, key, error, *, retry_after=None):
        self.db.execute(
            "UPDATE outbox SET attempts=attempts+1,last_error=?,next_attempt=?,failed_at=?, "
            "dispatch_started=0 "
            "WHERE id=?",
            (error, time.time() + (retry_after or 0), None if retry_after is not None else time.time(), key),
        )

    def defer_all(self, seconds):
        self.db.execute(
            "INSERT OR REPLACE INTO meta VALUES ('telegram_delivery_not_before',?)",
            (str(time.time() + seconds),),
        )
        self.db.execute(
            "UPDATE outbox SET next_attempt=MAX(next_attempt,?) WHERE sent=0 AND failed_at IS NULL",
            (time.time() + seconds,),
        )
