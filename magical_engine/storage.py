import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import UUID, uuid4


def encode(value: dict) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


class SessionStore:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self.connect()) as db, db:
            db.executescript("""
                BEGIN;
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
                CREATE TABLE IF NOT EXISTS group_sessions (
                    id TEXT PRIMARY KEY NOT NULL,
                    world_id TEXT NOT NULL,
                    context TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS group_participants (
                    session_id TEXT NOT NULL REFERENCES group_sessions(id),
                    character_id TEXT NOT NULL,
                    name TEXT NOT NULL,
                    card TEXT,
                    PRIMARY KEY(session_id, character_id),
                    CHECK (
                        (character_id = 'player' AND card IS NULL) OR
                        (character_id <> 'player' AND card IS NOT NULL)
                    )
                );
                CREATE TABLE IF NOT EXISTS group_rounds (
                    id TEXT PRIMARY KEY NOT NULL,
                    session_id TEXT NOT NULL REFERENCES group_sessions(id),
                    position INTEGER NOT NULL CHECK (typeof(position) = 'integer' AND position >= 0),
                    opening_sequence INTEGER NOT NULL DEFAULT 0 CHECK (opening_sequence = 0),
                    UNIQUE(session_id, id),
                    UNIQUE(session_id, position),
                    FOREIGN KEY (id, opening_sequence) REFERENCES group_events(round_id, sequence)
                        DEFERRABLE INITIALLY DEFERRED
                );
                CREATE TABLE IF NOT EXISTS group_events (
                    id TEXT PRIMARY KEY NOT NULL,
                    round_id TEXT NOT NULL,
                    session_id TEXT NOT NULL,
                    sequence INTEGER NOT NULL CHECK (typeof(sequence) = 'integer' AND sequence >= 0),
                    speaker_id TEXT NOT NULL,
                    content TEXT NOT NULL,
                    generation_id TEXT,
                    UNIQUE(round_id, sequence),
                    FOREIGN KEY (session_id, round_id) REFERENCES group_rounds(session_id, id),
                    FOREIGN KEY (session_id, speaker_id) REFERENCES group_participants(session_id, character_id),
                    CHECK (
                        (sequence = 0 AND speaker_id = 'player' AND generation_id IS NULL) OR
                        (sequence > 0 AND speaker_id <> 'player')
                    )
                );
                COMMIT;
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

    def create_group(self, session: dict) -> None:
        with closing(self.connect()) as db, db:
            db.execute(
                "INSERT INTO group_sessions VALUES (?, ?, ?, ?)",
                (session["id"], session["world_id"], encode(session["context"]), session["created_at"]),
            )
            db.executemany(
                "INSERT INTO group_participants VALUES (?, ?, ?, ?)",
                ((session["id"], member["character_id"], member["name"], member["card"])
                 for member in session["participants"]),
            )

    def list_groups(self) -> list[dict]:
        with closing(self.connect()) as db:
            rows = db.execute("""
                SELECT g.id, g.world_id, g.created_at, COUNT(p.character_id) AS npc_count
                FROM group_sessions AS g
                JOIN group_participants AS p ON p.session_id = g.id AND p.character_id <> 'player'
                GROUP BY g.id
                ORDER BY g.created_at DESC
            """)
            return [{**dict(row), "mode": "group"} for row in rows]

    def is_group(self, session_id: str) -> bool:
        with closing(self.connect()) as db:
            return db.execute("SELECT 1 FROM group_sessions WHERE id = ?", (session_id,)).fetchone() is not None

    def get_group(self, session_id: str) -> dict | None:
        with closing(self.connect()) as db:
            db.execute("BEGIN")
            session = db.execute("SELECT * FROM group_sessions WHERE id = ?", (session_id,)).fetchone()
            if not session:
                return None
            participants = [dict(row) for row in db.execute("""
                SELECT character_id, name, card FROM group_participants WHERE session_id = ?
                ORDER BY (character_id <> 'player'), rowid
            """, (session_id,))]
            rounds = {
                row["id"]: {**dict(row), "events": []}
                for row in db.execute("""
                    SELECT id, position FROM group_rounds WHERE session_id = ? ORDER BY position
                """, (session_id,))
            }
            for event in db.execute("""
                SELECT e.id, e.round_id, e.sequence, e.speaker_id, e.content, e.generation_id
                FROM group_rounds AS r
                JOIN group_events AS e ON e.session_id = r.session_id AND e.round_id = r.id
                WHERE r.session_id = ?
                ORDER BY r.position, e.sequence
            """, (session_id,)):
                item = dict(event)
                rounds[item.pop("round_id")]["events"].append(item)
            return {**dict(session), "mode": "group", "context": json.loads(session["context"]),
                    "participants": participants, "rounds": list(rounds.values())}

    def save_group_context(self, session_id: str, changes: dict) -> None:
        with closing(self.connect()) as db, db:
            db.execute("UPDATE group_sessions SET context = json_patch(context, ?) WHERE id = ?",
                       (encode(changes), session_id))

    def save_group_card(self, session_id: str, character_id: str, card: str) -> bool:
        with closing(self.connect()) as db, db:
            cursor = db.execute("""
                UPDATE group_participants SET card = ?
                WHERE session_id = ? AND character_id = ? AND character_id <> 'player'
            """, (card, session_id, character_id))
            return cursor.rowcount == 1

    def append_group_round(self, session_id: str, player_input: str, micro_turns: list[dict]) -> str:
        round_id = str(uuid4())
        events = [{"speaker_id": "player", "content": player_input}, *micro_turns]
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""
                INSERT INTO group_rounds (id, session_id, position)
                SELECT ?, ?, COALESCE(MAX(position) + 1, 0)
                FROM group_rounds WHERE session_id = ?
            """, (round_id, session_id, session_id))
            db.executemany("""
                INSERT INTO group_events (id, round_id, session_id, sequence, speaker_id, content, generation_id)
                VALUES (?, ?, ?, ?, ?, ?, ?)
            """, (
                (str(uuid4()), round_id, session_id, sequence, event["speaker_id"],
                 event["content"], event.get("generation_id"))
                for sequence, event in enumerate(events)
            ))
        return round_id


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
