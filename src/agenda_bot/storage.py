"""Estado operacional persistente. Eventos continuam no Google."""

import hashlib
import json
from pathlib import Path
import sqlite3
import time
import uuid
from contextlib import contextmanager


class Store:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        with self.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS events (
                    ref TEXT PRIMARY KEY, calendar_id TEXT NOT NULL,
                    event_id TEXT NOT NULL, UNIQUE(calendar_id, event_id)
                );
                CREATE TABLE IF NOT EXISTS operations (
                    id TEXT PRIMARY KEY, source TEXT UNIQUE NOT NULL,
                    owner INTEGER NOT NULL, calendar_id TEXT NOT NULL,
                    kind TEXT NOT NULL, payload TEXT NOT NULL,
                    fingerprint TEXT NOT NULL, created REAL NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending', result TEXT
                );
                CREATE TABLE IF NOT EXISTS reminders (
                    owner INTEGER NOT NULL, calendar_id TEXT NOT NULL, event_id TEXT NOT NULL,
                    title TEXT NOT NULL, start REAL NOT NULL, minutes INTEGER NOT NULL,
                    due REAL NOT NULL, status TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
                    next_attempt REAL NOT NULL, lease REAL, revision TEXT NOT NULL,
                    PRIMARY KEY(owner,calendar_id,event_id)
                );
            """)

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def reference(self, calendar_id: str, event_id: str) -> str:
        with self.connect() as db:
            row = db.execute("SELECT ref FROM events WHERE calendar_id=? AND event_id=?",
                             (calendar_id, event_id)).fetchone()
            if row:
                return row["ref"]
            ref = uuid.uuid4().hex[:12]
            db.execute("INSERT INTO events VALUES (?,?,?)", (ref, calendar_id, event_id))
            return ref

    def event_id(self, calendar_id: str, ref: str) -> str:
        with self.connect() as db:
            row = db.execute("SELECT event_id FROM events WHERE calendar_id=? AND ref=?",
                             (calendar_id, ref)).fetchone()
        if not row:
            raise ValueError("ID não encontrado. Consulte /agenda e copie o ID mostrado.")
        return row["event_id"]

    def prepare(self, source: str, owner: int, calendar_id: str, kind: str, payload: dict):
        source = f"{owner}:{calendar_id}:{source}"
        encoded = json.dumps(payload, sort_keys=True)
        semantic = {key: value for key, value in payload.items() if key not in ("conflicts", "original", "etag", "default_duration")}
        fingerprint = hashlib.sha256(json.dumps(semantic, sort_keys=True).encode()).hexdigest()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM operations WHERE source=?", (source,)).fetchone()
            if not row:
                row = db.execute(
                    "SELECT * FROM operations WHERE owner=? AND calendar_id=? AND kind=? "
                    "AND fingerprint=? AND ((created>? AND status IN ('pending','done')) OR status='executing') "
                    "ORDER BY created DESC LIMIT 1",
                    (owner, calendar_id, kind, fingerprint, time.time() - 300),
                ).fetchone()
            if row:
                return self.decode(row)
            operation_id = uuid.uuid4().hex
            db.execute("INSERT INTO operations(id,source,owner,calendar_id,kind,payload,fingerprint,created) "
                       "VALUES(?,?,?,?,?,?,?,?)",
                       (operation_id, source, owner, calendar_id, kind, encoded, fingerprint, time.time()))
        return self.get(operation_id)

    def by_source(self, source: str, owner: int, calendar_id: str):
        source = f"{owner}:{calendar_id}:{source}"
        with self.connect() as db:
            return self.decode(db.execute(
                "SELECT * FROM operations WHERE source=? AND owner=? AND calendar_id=?",
                (source, owner, calendar_id),
            ).fetchone())

    @staticmethod
    def decode(row):
        if row is None:
            return None
        operation = dict(row)
        operation["payload"] = json.loads(operation["payload"])
        return operation

    def get(self, operation_id: str):
        with self.connect() as db:
            return self.decode(db.execute("SELECT * FROM operations WHERE id=?", (operation_id,)).fetchone())

    def set_state(self, operation_id: str, status: str, *, payload=None, result=None):
        with self.connect() as db:
            db.execute("UPDATE operations SET status=?,result=? WHERE id=?", (status, result, operation_id))
            if payload is not None:
                db.execute("UPDATE operations SET payload=? WHERE id=?", (json.dumps(payload), operation_id))

    def unfinished(self, owner: int, calendar_id: str):
        with self.connect() as db:
            return [self.decode(row) for row in db.execute(
                "SELECT * FROM operations WHERE owner=? AND calendar_id=? "
                "AND status IN ('pending','executing') ORDER BY created DESC LIMIT 5",
                (owner, calendar_id),
            )]

    def reminder(self, owner: int, calendar_id: str, event_id: str):
        with self.connect() as db:
            row = db.execute("SELECT * FROM reminders WHERE owner=? AND calendar_id=? AND event_id=?",
                             (owner, calendar_id, event_id)).fetchone()
            return dict(row) if row else None

    @staticmethod
    def write_reminder(db, owner, calendar_id, event_id, title, start, minutes):
        db.execute("""INSERT INTO reminders
            (owner,calendar_id,event_id,title,start,minutes,due,status,attempts,next_attempt,lease,revision)
            VALUES(?,?,?,?,?,?,?,'pending',0,?,NULL,?)
            ON CONFLICT(owner,calendar_id,event_id) DO UPDATE SET
            title=excluded.title,start=excluded.start,minutes=excluded.minutes,due=excluded.due,
            status='pending',attempts=0,next_attempt=excluded.next_attempt,lease=NULL,revision=excluded.revision
            """, (owner, calendar_id, event_id, title, start, minutes, start - minutes*60,
                    start - minutes*60, uuid.uuid4().hex))

    def complete_operation(self, operation, event_id, result):
        # Estado done e lembrete alterados na mesma transação, depois do sucesso Google.
        payload = operation["payload"]
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if operation["kind"] == "delete":
                db.execute("UPDATE reminders SET status='cancelled',lease=NULL WHERE owner=? AND calendar_id=? AND event_id=?",
                           (operation["owner"], operation["calendar_id"], event_id))
            elif payload.get("reminder_minutes") is not None:
                from datetime import datetime
                self.write_reminder(db, operation["owner"], operation["calendar_id"], event_id,
                                    payload["title"], datetime.fromisoformat(payload["start"]).timestamp(),
                                    payload["reminder_minutes"])
            db.execute("UPDATE operations SET status='done',result=? WHERE id=?", (result, operation["id"]))

    def due_reminders(self, owner: int, calendar_id: str, now: float):
        with self.connect() as db:
            return [dict(row) for row in db.execute("""SELECT * FROM reminders
                WHERE owner=? AND calendar_id=? AND ((status='pending' AND next_attempt<=?)
                OR (status='sending' AND lease<=?)) ORDER BY due LIMIT 20""",
                (owner, calendar_id, now, now))]

    def claim_reminder(self, reminder: dict, now: float):
        with self.connect() as db:
            result = db.execute("""UPDATE reminders SET status='sending',attempts=attempts+1,lease=?
                WHERE owner=? AND calendar_id=? AND event_id=? AND revision=?
                AND ((status='pending' AND next_attempt<=?) OR (status='sending' AND lease<=?))""",
                (now+120, reminder["owner"], reminder["calendar_id"], reminder["event_id"],
                 reminder["revision"], now, now))
            return result.rowcount == 1

    def reminder_state(self, reminder: dict, status: str, next_attempt: float = 0):
        with self.connect() as db:
            db.execute("""UPDATE reminders SET status=?,next_attempt=?,lease=NULL
                WHERE owner=? AND calendar_id=? AND event_id=? AND revision=?""",
                (status, next_attempt, reminder["owner"], reminder["calendar_id"],
                 reminder["event_id"], reminder["revision"]))

    def reschedule_reminder(self, reminder: dict, title: str, start: float):
        with self.connect() as db:
            self.write_reminder(db, reminder["owner"], reminder["calendar_id"], reminder["event_id"],
                                title, start, reminder["minutes"])

    def list_reminders(self, owner: int, calendar_id: str):
        with self.connect() as db:
            return [dict(row) for row in db.execute("SELECT * FROM reminders WHERE owner=? AND calendar_id=? "
                "ORDER BY due DESC LIMIT 10", (owner, calendar_id))]
