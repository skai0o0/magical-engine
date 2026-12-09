from __future__ import annotations

import json
import os
import sqlite3
from collections.abc import Callable
from contextlib import closing, nullcontext
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import UUID, uuid4


def encode(value: dict) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


class RoundConflict(Exception):
    """The session mode or open Round changed before a write."""


class SessionStore:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self.connect()) as db, db:
            db.executescript("""
                BEGIN IMMEDIATE;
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
                CREATE TABLE IF NOT EXISTS group_generations (
                    id TEXT PRIMARY KEY NOT NULL,
                    session_id TEXT NOT NULL,
                    round_id TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    snapshot TEXT NOT NULL,
                    FOREIGN KEY (session_id, round_id) REFERENCES group_rounds(session_id, id)
                );
                CREATE INDEX IF NOT EXISTS group_generations_by_round
                    ON group_generations(session_id, round_id);
                CREATE INDEX IF NOT EXISTS group_events_by_generation
                    ON group_events(generation_id) WHERE generation_id IS NOT NULL;
                CREATE TRIGGER IF NOT EXISTS group_event_generation_insert
                BEFORE INSERT ON group_events
                WHEN EXISTS (
                    SELECT 1 FROM group_generations AS g WHERE g.id = NEW.generation_id
                    AND (g.session_id <> NEW.session_id OR g.round_id <> NEW.round_id)
                )
                BEGIN
                    SELECT RAISE(ABORT, 'Event generation must belong to the same session and round');
                END;
                CREATE TRIGGER IF NOT EXISTS group_event_generation_update
                BEFORE UPDATE OF generation_id, session_id, round_id ON group_events
                WHEN EXISTS (
                    SELECT 1 FROM group_generations AS g WHERE g.id = NEW.generation_id
                    AND (g.session_id <> NEW.session_id OR g.round_id <> NEW.round_id)
                )
                BEGIN
                    SELECT RAISE(ABORT, 'Event generation must belong to the same session and round');
                END;
                CREATE TRIGGER IF NOT EXISTS group_generation_event_insert
                BEFORE INSERT ON group_generations
                WHEN EXISTS (
                    SELECT 1 FROM group_events AS e WHERE e.generation_id = NEW.id
                    AND (e.session_id <> NEW.session_id OR e.round_id <> NEW.round_id)
                )
                BEGIN
                    SELECT RAISE(ABORT, 'Generation must belong to the same session and round as its events');
                END;
                CREATE TRIGGER IF NOT EXISTS group_generation_identity_update
                BEFORE UPDATE OF id, session_id, round_id ON group_generations
                BEGIN
                    SELECT RAISE(ABORT, 'Generation identity is immutable');
                END;
            """)
            self._migrate_sequential(db)
            self._migrate_event_observers(db)
            if not any(row["name"] == "context_mode" for row in db.execute("PRAGMA table_info(group_sessions)")):
                db.execute("""
                    ALTER TABLE group_sessions ADD COLUMN context_mode TEXT NOT NULL DEFAULT 'full'
                    CHECK (context_mode = 'full' OR (context_mode = 'isolated' AND generation_mode = 'sequential'))
                """)

    @staticmethod
    def _migrate_event_observers(db: sqlite3.Connection) -> None:
        existed = db.execute("""
            SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'group_event_observers'
        """).fetchone() is not None
        db.execute("CREATE UNIQUE INDEX IF NOT EXISTS group_events_session_identity ON group_events(session_id, id)")
        db.execute("""
            CREATE TABLE IF NOT EXISTS group_event_observers (
                event_id TEXT NOT NULL,
                session_id TEXT NOT NULL,
                observer_id TEXT NOT NULL,
                PRIMARY KEY(event_id, observer_id),
                FOREIGN KEY (session_id, event_id) REFERENCES group_events(session_id, id) ON DELETE CASCADE,
                FOREIGN KEY (session_id, observer_id) REFERENCES group_participants(session_id, character_id)
            )
        """)
        db.execute("""
            CREATE INDEX IF NOT EXISTS group_event_observers_by_session
                ON group_event_observers(session_id, observer_id, event_id)
        """)
        if not existed:
            db.execute("""
                INSERT INTO group_event_observers (event_id, session_id, observer_id)
                SELECT e.id, e.session_id, p.character_id
                FROM group_events AS e JOIN group_participants AS p ON p.session_id = e.session_id
            """)
        db.execute("""
            CREATE TRIGGER IF NOT EXISTS group_event_add_speaker_observer AFTER INSERT ON group_events
            BEGIN
                INSERT INTO group_event_observers (event_id, session_id, observer_id)
                VALUES (NEW.id, NEW.session_id, NEW.speaker_id);
            END
        """)
        db.execute("""
            CREATE TRIGGER IF NOT EXISTS group_event_keep_speaker_observer BEFORE DELETE ON group_event_observers
            WHEN EXISTS (SELECT 1 FROM group_events WHERE id = OLD.event_id AND speaker_id = OLD.observer_id)
            BEGIN
                SELECT RAISE(ABORT, 'Speaker must observe their event');
            END
        """)
        db.execute("""
            CREATE TRIGGER IF NOT EXISTS group_event_observer_identity_update BEFORE UPDATE ON group_event_observers
            BEGIN
                SELECT RAISE(ABORT, 'Event observer identity is immutable');
            END
        """)
        db.execute("""
            CREATE TRIGGER IF NOT EXISTS group_event_visibility_identity_update
            BEFORE UPDATE OF id, session_id, speaker_id ON group_events
            WHEN NEW.id <> OLD.id OR NEW.session_id <> OLD.session_id OR NEW.speaker_id <> OLD.speaker_id
            BEGIN
                SELECT RAISE(ABORT, 'Event visibility identity is immutable');
            END
        """)

    @staticmethod
    def _migrate_sequential(db: sqlite3.Connection) -> None:
        modes = "TEXT NOT NULL DEFAULT 'batch' CHECK (generation_mode IN ('batch', 'sequential'))"
        columns = {
            "group_sessions": {"generation_mode": modes},
            "group_rounds": {
                "generation_mode": modes,
                "state": "TEXT NOT NULL DEFAULT 'closed' CHECK (state = 'closed' OR "
                         "(state = 'open' AND generation_mode = 'sequential'))",
                "api_calls": "INTEGER NOT NULL DEFAULT 0 CHECK (typeof(api_calls) = 'integer' AND api_calls >= 0)",
            },
        }
        for table, additions in columns.items():
            existing = {row["name"] for row in db.execute(f"PRAGMA table_info({table})")}
            for column, declaration in additions.items():
                if column not in existing:
                    db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {declaration}")
        db.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS group_single_open_round ON group_rounds(session_id)
            WHERE state = 'open'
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
                "INSERT INTO group_sessions (id, world_id, context, created_at) VALUES (?, ?, ?, ?)",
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
        return self.group_generation_mode(session_id) is not None

    def group_generation_mode(self, session_id: str) -> str | None:
        with closing(self.connect()) as db:
            row = db.execute("SELECT generation_mode FROM group_sessions WHERE id = ?", (session_id,)).fetchone()
            return row["generation_mode"] if row is not None else None

    def get_group(self, session_id: str, *, transaction: sqlite3.Connection | None = None) -> dict | None:
        connection = closing(self.connect()) if transaction is None else nullcontext(transaction)
        with connection as db:
            if transaction is None:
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
                    SELECT r.id, r.position, r.generation_mode, r.state, (
                        SELECT g.id FROM group_generations AS g
                        WHERE g.session_id = r.session_id AND g.round_id = r.id
                        ORDER BY g.rowid DESC LIMIT 1
                    ) AS generation_id,
                    CASE WHEN r.generation_mode = 'sequential' THEN r.api_calls
                         ELSE COALESCE((
                            SELECT SUM(json_extract(g.snapshot, '$.api_calls')) FROM group_generations AS g
                            WHERE g.session_id = r.session_id AND g.round_id = r.id
                         ), 0)
                    END AS api_calls
                    FROM group_rounds AS r WHERE r.session_id = ? ORDER BY r.position
                """, (session_id,))
            }
            observers: dict[str, list[str]] = {}
            for row in db.execute("""
                SELECT event_id, observer_id FROM group_event_observers WHERE session_id = ?
                ORDER BY (observer_id <> 'player'), observer_id
            """, (session_id,)):
                observers.setdefault(row["event_id"], []).append(row["observer_id"])
            for event in db.execute("""
                SELECT e.id, e.round_id, e.sequence, e.speaker_id, e.content, e.generation_id
                FROM group_rounds AS r
                JOIN group_events AS e ON e.session_id = r.session_id AND e.round_id = r.id
                WHERE r.session_id = ?
                ORDER BY r.position, e.sequence
            """, (session_id,)):
                item = dict(event)
                item["observer_ids"] = observers.get(item["id"], [])
                rounds[item.pop("round_id")]["events"].append(item)
            for item in rounds.values():
                if item["generation_mode"] == "sequential":
                    item["generations"] = []
            for row in db.execute("""
                SELECT g.id, g.round_id, e.speaker_id,
                       json_extract(g.snapshot, '$.context_mode') AS context_mode,
                       json_extract(g.snapshot, '$.usage') AS usage,
                       json_extract(g.snapshot, '$.latency_ms') AS latency_ms
                FROM group_events AS e
                JOIN group_rounds AS r ON r.session_id = e.session_id AND r.id = e.round_id
                JOIN group_generations AS g ON g.session_id = e.session_id AND g.round_id = e.round_id
                                           AND g.id = e.generation_id
                WHERE r.session_id = ? AND r.generation_mode = 'sequential'
                ORDER BY r.position, e.sequence
            """, (session_id,)):
                summary = dict(row)
                if summary["context_mode"] is None:
                    del summary["context_mode"]
                summary["usage"] = json.loads(summary["usage"]) if summary["usage"] is not None else None
                rounds[summary.pop("round_id")]["generations"].append(summary)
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

    def append_group_round(
        self, session_id: str, player_input: str, micro_turns: list[dict],
        *, player_observer_ids: list[str] | None = None,
    ) -> str:
        return self._write_group_round(
            session_id, player_input, micro_turns, player_observer_ids=player_observer_ids,
        )["id"]

    def append_group_batch(
        self, session_id: str, player_input: str, snapshot: dict, legacy_scenario: str | None,
    ) -> dict:
        return self._write_group_round(
            session_id, player_input, snapshot["micro_turns"], snapshot, legacy_scenario,
        )

    def set_group_generation_mode(self, session_id: str, mode: str, context_mode: str = "full") -> bool:
        with closing(self.connect()) as db, db:
            cursor = db.execute("""
                UPDATE group_sessions SET generation_mode = ?, context_mode = ? WHERE id = ?
                AND NOT EXISTS (SELECT 1 FROM group_rounds WHERE session_id = ? AND state = 'open')
            """, (mode, context_mode, session_id, session_id))
            return cursor.rowcount == 1

    def open_sequential_round(
        self, session_id: str, player_input: str, *, context_mode: str = "full",
        player_observer_ids: list[str] | None = None,
    ) -> None:
        self._write_group_round(
            session_id, player_input, [], sequential=True, context_mode=context_mode,
            player_observer_ids=player_observer_ids,
        )

    def close_sequential_round(self, session_id: str, round_id: str) -> bool:
        with closing(self.connect()) as db, db:
            cursor = db.execute("""
                UPDATE group_rounds SET state = 'closed'
                WHERE id = ? AND session_id = ? AND generation_mode = 'sequential' AND state = 'open'
            """, (round_id, session_id))
            return cursor.rowcount == 1

    def record_round_dispatch(
        self, session_id: str, round_id: str, *, validate_state: Callable[[dict | None], None] | None = None,
    ) -> int:
        with closing(self.connect()) as db, db:
            if validate_state is not None:
                db.execute("BEGIN IMMEDIATE")
                validate_state(self.get_group(session_id, transaction=db))
            row = db.execute("""
                UPDATE group_rounds SET api_calls = api_calls + 1
                WHERE id = ? AND session_id = ? AND generation_mode = 'sequential' AND state = 'open'
                RETURNING api_calls
            """, (round_id, session_id)).fetchone()
            if row is None:
                raise RoundConflict("Round Sequential không còn mở.")
            return row["api_calls"]

    def append_sequential_generation(
        self, session_id: str, round_id: str, sequence: int, snapshot: dict, legacy_scenario: str,
        *, validate_state: Callable[[dict | None], None] | None = None,
    ) -> dict:
        turn, = snapshot["micro_turns"]
        event = {**turn, "id": str(uuid4()), "sequence": sequence, "generation_id": snapshot["id"]}
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if validate_state is not None:
                validate_state(self.get_group(session_id, transaction=db))
            row = db.execute("""
                SELECT (
                    SELECT MAX(sequence) + 1 FROM group_events WHERE session_id = ? AND round_id = ?
                ) AS next_sequence
                FROM group_rounds WHERE session_id = ? AND id = ?
                AND generation_mode = 'sequential' AND state = 'open'
            """, (session_id, round_id, session_id, round_id)).fetchone()
            if row is None or row["next_sequence"] != sequence:
                raise RoundConflict("Round đã thay đổi. Hãy mở lại phiên trước khi sinh phản hồi.")
            if snapshot.get("context_mode") == "isolated":
                snapshot = {**snapshot, "event": event}
            self._insert_generation(db, session_id, round_id, snapshot, legacy_scenario)
            self._insert_group_events(db, session_id, round_id, [event])
        return event

    def get_group_generation(
        self, session_id: str, generation_id: str, *, observer_id: str | None = None,
    ) -> dict | None:
        with closing(self.connect()) as db:
            db.execute("BEGIN")
            row = db.execute("""
                SELECT g.round_id, g.snapshot FROM group_generations AS g WHERE g.session_id = ? AND g.id = ?
                AND (? IS NULL OR NOT EXISTS (
                    SELECT 1 FROM group_events AS e
                    WHERE e.session_id = g.session_id AND e.round_id = g.round_id AND e.generation_id = g.id
                    AND NOT EXISTS (
                        SELECT 1 FROM group_event_observers AS o
                        WHERE o.event_id = e.id AND o.session_id = e.session_id AND o.observer_id = ?
                    )
                ))
            """, (session_id, generation_id, observer_id, observer_id)).fetchone()
            if row is None:
                return None
            snapshot = json.loads(row["snapshot"])
            if observer_id is not None:
                if snapshot.get("context_mode") == "isolated":
                    return None
                context = snapshot.get("context", {})
                rounds = context.get("history", []) + [context.get("current_round") or {}]
                referenced = {event.get("event_id", event.get("id"))
                              for round_ in rounds for event in round_.get("events", [])}
                referenced.discard(None)
                if referenced:
                    unseen = db.execute("""
                        SELECT e.id FROM group_events AS e WHERE e.session_id = ? AND NOT EXISTS (
                            SELECT 1 FROM group_event_observers AS o
                            WHERE o.event_id = e.id AND o.session_id = e.session_id AND o.observer_id = ?
                        )
                    """, (session_id, observer_id))
                    if any(event["id"] in referenced for event in unseen):
                        return None
            return {**snapshot, "round_id": row["round_id"]}

    def _write_group_round(
        self, session_id: str, player_input: str, micro_turns: list[dict],
        snapshot: dict | None = None, legacy_scenario: str | None = None,
        *, sequential: bool = False, context_mode: str = "full", player_observer_ids: list[str] | None = None,
    ) -> dict:
        round_id = str(uuid4())
        generation_id = snapshot["id"] if snapshot is not None else None
        events = [{"id": str(uuid4()), "sequence": 0, "speaker_id": "player", "content": player_input,
                   "generation_id": None, "observer_ids": player_observer_ids}]
        events.extend({
            "id": str(uuid4()), "sequence": sequence, "speaker_id": event["speaker_id"],
            "content": event["content"], "generation_id": generation_id or event.get("generation_id"),
            "observer_ids": event.get("observer_ids"),
        } for sequence, event in enumerate(micro_turns, start=1))
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            mode, state = ("sequential", "open") if sequential else ("batch", "closed")
            if sequential or snapshot is not None:
                group = db.execute("""
                    SELECT generation_mode, context_mode, EXISTS (
                        SELECT 1 FROM group_rounds WHERE session_id = ? AND state = 'open'
                    ) AS already_open
                    FROM group_sessions WHERE id = ?
                """, (session_id, session_id)).fetchone()
                if (group is None or group["generation_mode"] != mode or group["already_open"]
                        or group["context_mode"] != context_mode):
                    raise RoundConflict("Chế độ phiên hoặc trạng thái Round đã thay đổi.")
            position = db.execute("""
                INSERT INTO group_rounds (id, session_id, position, generation_mode, state)
                SELECT ?, ?, COALESCE(MAX(position) + 1, 0), ?, ?
                FROM group_rounds WHERE session_id = ?
                RETURNING position
            """, (round_id, session_id, mode, state, session_id)).fetchone()["position"]
            if snapshot is not None:
                self._insert_generation(db, session_id, round_id, snapshot, legacy_scenario)
            self._insert_group_events(db, session_id, round_id, events)
        return {"id": round_id, "position": position, "generation_id": generation_id, "events": events,
                "generation_mode": mode, "state": state, "api_calls": snapshot["api_calls"] if snapshot else 0}

    @staticmethod
    def _insert_generation(
        db: sqlite3.Connection, session_id: str, round_id: str, snapshot: dict, legacy_scenario: str | None,
    ) -> None:
        db.execute("""
            INSERT INTO group_generations (id, session_id, round_id, created_at, snapshot)
            VALUES (?, ?, ?, ?, ?)
        """, (snapshot["id"], session_id, round_id, snapshot["created_at"], encode(snapshot)))
        if legacy_scenario is not None:
            db.execute("""
                UPDATE group_sessions SET context = json_patch(context, ?)
                WHERE id = ? AND json_extract(context, '$.scenario') = ?
            """, (encode({"scenario": snapshot["context"]["sources"]["scenario"]}),
                  session_id, legacy_scenario))

    @staticmethod
    def _insert_group_events(db: sqlite3.Connection, session_id: str, round_id: str, events: list[dict]) -> None:
        members = {row["character_id"] for row in db.execute("""
            SELECT character_id FROM group_participants WHERE session_id = ?
        """, (session_id,))}
        db.executemany("""
            INSERT INTO group_events (id, round_id, session_id, sequence, speaker_id, content, generation_id)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (
            (event["id"], round_id, session_id, event["sequence"], event["speaker_id"],
             event["content"], event["generation_id"]) for event in events
        ))
        for event in events:
            speaker = event["speaker_id"]
            observer_ids = event.get("observer_ids")
            if observer_ids is None:
                observers = members
            else:
                if not isinstance(observer_ids, list) or any(not isinstance(item, str) for item in observer_ids):
                    raise sqlite3.IntegrityError("Observer IDs must be a list of strings")
                observers = set(observer_ids)
                if len(observers) != len(observer_ids):
                    raise sqlite3.IntegrityError("Observer IDs must be unique")
                if speaker not in observers:
                    raise sqlite3.IntegrityError("Speaker must observe their event")
                if not observers <= members:
                    raise sqlite3.IntegrityError("Observer must belong to the same session")
            event["observer_ids"] = sorted(observers, key=lambda item: (item != "player", item))
            db.executemany("""
                INSERT INTO group_event_observers (event_id, session_id, observer_id) VALUES (?, ?, ?)
            """, ((event["id"], session_id, observer) for observer in event["observer_ids"] if observer != speaker))


def write_new_snapshot(path: Path, snapshot: dict) -> None:
    temporary = NamedTemporaryFile(dir=path.parent, delete=False)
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


class BaselineStore:
    def __init__(self, directory: Path):
        self.directory = directory
        directory.mkdir(parents=True, exist_ok=True)

    def create(self, snapshot: dict) -> None:
        write_new_snapshot(self.path(UUID(snapshot["id"])), snapshot)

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


class DecisionSnapshotStore:
    def __init__(self, directory: Path):
        self.directory = directory

    def create(self, snapshot: dict) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        write_new_snapshot(self.directory / f"{UUID(snapshot['id'])}.json", snapshot)

    def read(self, decision_id: UUID) -> dict | None:
        try:
            return json.loads((self.directory / f"{decision_id}.json").read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None

    def list_scope(self, session_id: str, round_id: str, npc_id: str) -> list[dict]:
        matches = []
        for path in self.directory.glob("*.json"):
            snapshot = json.loads(path.read_text(encoding="utf-8"))
            trace = snapshot["trace"]
            if (trace["session_id"], trace["round_id"], trace["npc_id"]) == (session_id, round_id, npc_id):
                if snapshot.get("schema_version") == 3:
                    matches.append({"id": snapshot["id"], "created_at": snapshot["created_at"], "mode": "native",
                                    "kind": ", ".join(question["question_id"] for question in snapshot["questions"]),
                                    "failed": snapshot["error"] is not None or any(
                                        answer["error"] is not None for answer in snapshot["answers"].values())})
                    continue
                matches.append({
                    "id": snapshot["id"], "created_at": snapshot["created_at"],
                    "kind": snapshot["question"]["kind"], "failed": snapshot["error"] is not None,
                })
                if snapshot.get("schema_version") == 2:
                    matches[-1]["mode"] = "live"
        return sorted(matches, key=lambda item: (item["created_at"], item["id"]), reverse=True)
