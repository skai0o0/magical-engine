import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import UUID


def encode(value: dict) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


class SessionStore:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self.connect()) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS sessions (
                    id TEXT PRIMARY KEY,
                    world_id TEXT NOT NULL,
                    npc_id TEXT NOT NULL,
                    context TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS turns (
                    id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL REFERENCES sessions(id),
                    position INTEGER NOT NULL,
                    snapshot TEXT NOT NULL,
                    UNIQUE(session_id, position)
                );
            """)

    def connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        return db

    def create(self, session: dict) -> None:
        with closing(self.connect()) as db, db:
            db.execute(
                "INSERT INTO sessions VALUES (?, ?, ?, ?, ?)",
                (session["id"], session["world_id"], session["npc_id"],
                 encode(session["context"]), session["created_at"]),
            )

    def list(self) -> list[dict]:
        with closing(self.connect()) as db:
            return [dict(row) for row in db.execute(
                "SELECT id, world_id, npc_id, created_at FROM sessions ORDER BY created_at DESC"
            )]

    def get(self, session_id: str) -> dict | None:
        with closing(self.connect()) as db:
            db.execute("BEGIN")
            session = db.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()
            if not session:
                return None
            rows = db.execute(
                "SELECT snapshot FROM turns WHERE session_id = ? ORDER BY position",
                (session_id,),
            )
            return {**dict(session), "context": json.loads(session["context"]),
                    "turns": [json.loads(row["snapshot"]) for row in rows]}

    def save_context(self, session_id: str, context: dict) -> None:
        with closing(self.connect()) as db, db:
            db.execute("UPDATE sessions SET context = ? WHERE id = ?", (encode(context), session_id))

    def save_turn(
        self, session_id: str, turn: dict, expected_last_id: str | None, regenerate: bool
    ) -> bool:
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            last = db.execute(
                "SELECT id, position FROM turns WHERE session_id = ? ORDER BY position DESC LIMIT 1",
                (session_id,),
            ).fetchone()
            if (last["id"] if last else None) != expected_last_id:
                return False
            if regenerate:
                db.execute("UPDATE turns SET id = ?, snapshot = ? WHERE id = ?",
                           (turn["id"], encode(turn), expected_last_id))
            else:
                position = last["position"] + 1 if last else 0
                db.execute("INSERT INTO turns VALUES (?, ?, ?, ?)",
                           (turn["id"], session_id, position, encode(turn)))
            return True


class BaselineStore:
    def __init__(self, directory: Path):
        self.directory = directory
        directory.mkdir(parents=True, exist_ok=True)

    def create(self, snapshot: dict) -> None:
        path = self.path(UUID(snapshot["id"]))
        temporary = NamedTemporaryFile(dir=self.directory, delete=False)
        try:
            with temporary:
                temporary.write((json.dumps(
                    snapshot, ensure_ascii=False, indent=2, allow_nan=False
                ) + "\n").encode("utf-8"))
                temporary.flush()
                os.fsync(temporary.fileno())
            os.link(temporary.name, path)
        finally:
            Path(temporary.name).unlink(missing_ok=True)

    def path(self, baseline_id: UUID) -> Path:
        return self.directory / f"{baseline_id}.json"

    def list(self) -> list[dict]:
        entries = []
        for path in self.directory.glob("*.json"):
            value = json.loads(path.read_text(encoding="utf-8"))
            entries.append({key: value[key] for key in (
                "id", "approved_at", "comment", "npc_id", "session_id"
            )})
        return sorted(entries, key=lambda entry: entry["approved_at"], reverse=True)
