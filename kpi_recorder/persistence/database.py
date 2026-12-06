"""Additive, transactional migrations for existing bot databases."""

import json
import sqlite3
import uuid
from contextlib import contextmanager
from pathlib import Path

from ..bot.updates import identity


@contextmanager
def atomic(db: sqlite3.Connection):
    if db.in_transaction:
        savepoint = "nested_" + uuid.uuid4().hex
        db.execute(f"SAVEPOINT {savepoint}")
        try:
            yield
            db.execute(f"RELEASE SAVEPOINT {savepoint}")
        except BaseException:
            db.execute(f"ROLLBACK TO SAVEPOINT {savepoint}")
            db.execute(f"RELEASE SAVEPOINT {savepoint}")
            raise
        return
    db.execute("BEGIN IMMEDIATE")
    try:
        yield
        db.execute("COMMIT")
    except BaseException:
        db.execute("ROLLBACK")
        raise


def open_database(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    db = sqlite3.connect(path, isolation_level=None)
    path.chmod(0o600)
    db.row_factory = sqlite3.Row
    db.executescript("""
        PRAGMA journal_mode=WAL;
        PRAGMA synchronous=FULL;
        PRAGMA busy_timeout=5000;
        CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS sessions (chat_id INTEGER PRIMARY KEY, payload TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS inbox (
            id INTEGER PRIMARY KEY, payload TEXT NOT NULL, done INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS jobs (
            id TEXT PRIMARY KEY, chat_id INTEGER NOT NULL, user_id INTEGER NOT NULL,
            state TEXT NOT NULL, payload TEXT NOT NULL, provider_id TEXT UNIQUE,
            next_attempt REAL NOT NULL DEFAULT 0, created REAL NOT NULL, updated REAL NOT NULL
        );
        CREATE INDEX IF NOT EXISTS jobs_due ON jobs(state,next_attempt);
        CREATE INDEX IF NOT EXISTS jobs_user_state ON jobs(user_id,state,created DESC);
        CREATE TABLE IF NOT EXISTS webhook_events (id TEXT PRIMARY KEY, received REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS outbox (
            id TEXT PRIMARY KEY, chat_id INTEGER NOT NULL, payload TEXT NOT NULL,
            sent INTEGER NOT NULL DEFAULT 0, next_attempt REAL NOT NULL DEFAULT 0
        );
    """)
    with atomic(db):
        for table, columns in {
            "inbox": {
                "attempts": "INTEGER NOT NULL DEFAULT 0",
                "next_attempt": "REAL NOT NULL DEFAULT 0",
                "failed_at": "REAL",
                "last_error": "TEXT",
                "chat_id": "INTEGER",
            },
            "outbox": {
                "attempts": "INTEGER NOT NULL DEFAULT 0",
                "failed_at": "REAL",
                "last_error": "TEXT",
                "thread_id": "INTEGER NOT NULL DEFAULT 0",
                "forum_job": "TEXT",
                "attachment": "TEXT",
                "dispatch_started": "INTEGER NOT NULL DEFAULT 0",
            },
        }.items():
            existing = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
            for name, definition in columns.items():
                if name not in existing:
                    db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")
        db.execute("CREATE INDEX IF NOT EXISTS inbox_due ON inbox(done,failed_at,next_attempt,id)")
        db.execute("CREATE INDEX IF NOT EXISTS inbox_chat_order ON inbox(chat_id,done,id)")
        db.execute("CREATE INDEX IF NOT EXISTS outbox_chat_order ON outbox(chat_id,sent)")
        db.execute("CREATE INDEX IF NOT EXISTS outbox_due ON outbox(sent,failed_at,next_attempt)")
        db.execute("CREATE INDEX IF NOT EXISTS outbox_topic_order ON outbox(chat_id,thread_id,sent)")
        db.execute("INSERT OR REPLACE INTO meta VALUES ('schema_version','3')")
        for row in db.execute("SELECT id,payload FROM inbox WHERE done=0 AND chat_id IS NULL").fetchall():
            try:
                update = json.loads(row["payload"])
                chat_id, _ = identity(update) if isinstance(update, dict) else (None, None)
                db.execute("UPDATE inbox SET chat_id=? WHERE id=?", (chat_id, row["id"]))
            except (ValueError, TypeError):
                pass  # Inbox.next_update isolates corrupt payloads after migration.
    return db
