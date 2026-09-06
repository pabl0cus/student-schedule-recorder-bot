"""Durable intake with bounded retries; a poison update cannot block another chat."""

import json
import time

from ..bot.updates import identity
from .database import atomic


class Inbox:
    def __init__(self, db):
        self.db = db

    def ingest(self, updates: list[dict]):
        if not updates:
            return
        with atomic(self.db):
            for update in updates:
                chat_id, _ = identity(update)
                self.db.execute(
                    "INSERT OR IGNORE INTO inbox(id,payload,chat_id) VALUES (?,?,?)",
                    (update["update_id"], json.dumps(update, ensure_ascii=False), chat_id),
                )
            self.db.execute(
                "INSERT OR REPLACE INTO meta VALUES ('telegram_offset',?)",
                (str(max(self.offset(), max(u["update_id"] for u in updates) + 1)),),
            )

    def offset(self) -> int:
        row = self.db.execute("SELECT value FROM meta WHERE key='telegram_offset'").fetchone()
        return int(row[0]) if row else 0

    def next_update(self) -> dict | None:
        while row := self.db.execute(
            "SELECT i.id,i.payload FROM inbox i WHERE i.done=0 AND i.failed_at IS NULL AND i.next_attempt<=? "
            "AND NOT EXISTS (SELECT 1 FROM inbox earlier WHERE earlier.id<i.id AND earlier.done=0 "
            "AND earlier.failed_at IS NULL AND earlier.chat_id=i.chat_id) ORDER BY i.id LIMIT 1",
            (time.time(),),
        ).fetchone():
            try:
                update = json.loads(row["payload"])
                if not isinstance(update, dict) or update.get("update_id") != row["id"]:
                    raise ValueError
                return update
            except (ValueError, TypeError):
                self.failed(row["id"], "InvalidPayload", permanent=True)
        return None

    def done(self, update_id: int):
        self.db.execute("UPDATE inbox SET done=1,payload='{}',last_error=NULL WHERE id=?", (update_id,))

    def failed(self, update_id: int, error: str, *, permanent: bool = False) -> bool:
        row = self.db.execute("SELECT attempts FROM inbox WHERE id=?", (update_id,)).fetchone()
        attempts = row[0] + 1
        terminal = permanent or attempts >= 3
        self.db.execute(
            "UPDATE inbox SET attempts=?,next_attempt=?,last_error=?,failed_at=?,"
            "payload=CASE WHEN ? THEN '{}' ELSE payload END WHERE id=?",
            (
                attempts,
                time.time() + 5 * attempts,
                error,
                time.time() if terminal else None,
                terminal,
                update_id,
            ),
        )
        return terminal
