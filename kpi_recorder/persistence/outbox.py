"""Messages have distinct delivered, pending and failed outcomes."""

import json
import time

from ..bot.chunks import split_payload
from ..presentation import message_payload
from .database import atomic


class Outbox:
    def __init__(self, db):
        self.db = db

    def emit(self, key, chat_id, text, buttons=None, *, photo_asset=None):
        payload = message_payload(text, buttons)
        parts = split_payload(payload, 1024 if photo_asset else 4096)
        with atomic(self.db):
            for index, part in enumerate(parts):
                if photo_asset and index == 0:
                    part["_photo_asset"] = photo_asset
                part_id = key if index == 0 else f"{key}:part:{index}"
                self.db.execute(
                    "INSERT OR IGNORE INTO outbox(id,chat_id,payload) VALUES (?,?,?)",
                    (part_id, chat_id, json.dumps(part, ensure_ascii=False, separators=(",", ":"))),
                )

    def pending(self):
        pause = self.db.execute("SELECT value FROM meta WHERE key='telegram_delivery_not_before'").fetchone()
        if pause and float(pause[0]) > time.time():
            return []
        return self.db.execute(
            "SELECT o.* FROM outbox o WHERE o.sent=0 AND o.failed_at IS NULL AND o.next_attempt<=? "
            "AND NOT EXISTS (SELECT 1 FROM outbox earlier WHERE earlier.rowid<o.rowid AND earlier.sent=0 "
            "AND earlier.failed_at IS NULL AND earlier.chat_id=o.chat_id) ORDER BY o.rowid LIMIT 20",
            (time.time(),),
        ).fetchall()

    def delivered(self, key):
        self.db.execute("UPDATE outbox SET sent=1,last_error=NULL WHERE id=?", (key,))

    def failed(self, key, error, *, retry_after=None):
        self.db.execute(
            "UPDATE outbox SET attempts=attempts+1,last_error=?,next_attempt=?,failed_at=? WHERE id=?",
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
