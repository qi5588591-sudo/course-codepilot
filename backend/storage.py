import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path


class Store:
    def __init__(self, path: str):
        self.path = path
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS tasks (
                id TEXT PRIMARY KEY, created_at TEXT, kind TEXT, language TEXT,
                requirement TEXT, result TEXT NOT NULL)""")
            if "thread_id" not in {r[1] for r in db.execute("PRAGMA table_info(tasks)")}:
                db.execute("ALTER TABLE tasks ADD COLUMN thread_id TEXT")
            db.execute("CREATE INDEX IF NOT EXISTS tasks_thread ON tasks(thread_id)")

    def connect(self):
        return sqlite3.connect(self.path, timeout=15)

    def save(self, id: str, kind: str, language: str, requirement: str, result: dict,
             thread_id: str | None = None):
        with self.connect() as db:
            db.execute("INSERT INTO tasks (id,created_at,kind,language,requirement,result,thread_id) VALUES (?,?,?,?,?,?,?)", (
                id, datetime.now(timezone.utc).isoformat(), kind, language, requirement,
                json.dumps(result, ensure_ascii=False), thread_id,
            ))

    def list(self, limit: int = 30, offset: int = 0, grouped: bool = False):
        where = ("WHERE rowid IN (SELECT MAX(rowid) FROM tasks GROUP BY COALESCE(thread_id,id))"
                 if grouped else "")
        with self.connect() as db:
            db.row_factory = sqlite3.Row
            return [dict(r) for r in db.execute(
                f"SELECT id,created_at,kind,language,requirement,thread_id FROM tasks {where} ORDER BY rowid DESC LIMIT ? OFFSET ?",
                (limit, offset),
            )]

    def turns(self, thread_id: str, limit: int = 30):
        with self.connect() as db:
            rows = db.execute(
                "SELECT requirement,result FROM tasks WHERE thread_id=? ORDER BY rowid DESC LIMIT ?",
                (thread_id, limit),
            ).fetchall()
        return [{"requirement": question, "result": json.loads(result)}
                for question, result in reversed(rows)]

    def get(self, id: str):
        with self.connect() as db:
            row = db.execute("SELECT result FROM tasks WHERE id=?", (id,)).fetchone()
            return json.loads(row[0]) if row else None
