"""Durable reservation and a process-owned lock for live Decision dispatch."""

import json
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from uuid import UUID, uuid4

from .core import now
from .decision import DecisionRequestError
from .decision_profile import DecisionLimits, StrictModel, json_bytes
from .storage import DecisionSnapshotStore


class DecisionGrantInput(DecisionLimits):
    profile_revision: str
    expected_grant_id: UUID | None


class DecisionConfirmation(StrictModel):
    preview_id: UUID
    confirmation_id: UUID


class DecisionJournal:
    def __init__(self, directory: Path, filename: str = "decision-dispatch"):
        self.path = directory / f"{filename}.sqlite"
        self.lock_path = directory / "decision-dispatch-lock.sqlite"
        with closing(self.connect()) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS decision_grant (
                    id TEXT PRIMARY KEY, revision TEXT NOT NULL, limits TEXT NOT NULL,
                    created_at TEXT NOT NULL, revoked_at TEXT
                );
                CREATE UNIQUE INDEX IF NOT EXISTS live_grant ON decision_grant((1)) WHERE revoked_at IS NULL;
                CREATE TABLE IF NOT EXISTS decision_attempt (
                    id TEXT PRIMARY KEY, preview_id TEXT NOT NULL UNIQUE,
                    confirmation_id TEXT NOT NULL UNIQUE, grant_id TEXT NOT NULL REFERENCES decision_grant(id),
                    session_id TEXT NOT NULL, round_id TEXT NOT NULL,
                    prompt_tokens INTEGER NOT NULL, completion_tokens INTEGER NOT NULL,
                    pending_snapshot BLOB NOT NULL, finished INTEGER NOT NULL DEFAULT 0, drift INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS decision_receipt (
                    attempt_id TEXT PRIMARY KEY REFERENCES decision_attempt(id),
                    snapshot_sha256 TEXT NOT NULL,
                    dispatch_state TEXT NOT NULL
                );
            """)

    def connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA synchronous=FULL")
        return db

    @contextmanager
    def transaction(self):
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            yield db

    @contextmanager
    def worker(self):
        # A separate SQLite file holds the OS lock across await points. All ledger
        # writes commit independently. A dead process releases the lock.
        with closing(sqlite3.connect(self.lock_path, timeout=0)) as db:
            try:
                db.execute("BEGIN EXCLUSIVE")
            except sqlite3.OperationalError as error:
                if error.sqlite_errorcode not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                    raise
                yield False
            else:
                yield True

    @staticmethod
    def active(db, revision: str | None) -> dict | None:
        row = db.execute("SELECT * FROM decision_grant WHERE revoked_at IS NULL").fetchone()
        if row is None:
            return None
        limits = json.loads(row["limits"])
        used = dict(db.execute("""
            SELECT COUNT(*) AS max_dispatches, COALESCE(SUM(prompt_tokens),0) AS total_prompt_tokens,
                   COALESCE(SUM(completion_tokens),0) AS total_completion_tokens,
                   COALESCE(SUM(json_extract(pending_snapshot, '$.budget.question_count')),0) AS total_questions,
                   COALESCE(SUM(json_extract(pending_snapshot, '$.budget.request_bytes')),0) AS total_body_bytes
            FROM decision_attempt WHERE grant_id=?
        """, (row["id"],)).fetchone())
        used = {key: used[key] for key in limits}
        remaining = {key: limits[key] - used[key] for key in limits}
        state = ("revision_mismatch" if revision != row["revision"] else
                 "exhausted" if not all(remaining.values()) else "active")
        return {"id": row["id"], "profile_revision": row["revision"], "created_at": row["created_at"],
                "limits": limits, "reserved": used, "remaining": remaining, "state": state}

    def grant(self, revision: str | None) -> dict | None:
        with closing(self.connect()) as db, db:
            db.execute("BEGIN")
            return self.active(db, revision)

    def issue(self, db, revision: str, limits: dict, expected_id: str | None) -> dict:
        current = self.active(db, revision)
        if (current["id"] if current else None) != expected_id:
            raise DecisionRequestError("Grant đã thay đổi.", 409, "grant_conflict")
        if current:
            self.revoke(db, current["id"])
        db.execute("INSERT INTO decision_grant(id, revision, limits, created_at) VALUES (?, ?, ?, ?)",
                   (str(uuid4()), revision, json_bytes(limits), now()))
        return self.active(db, revision)

    @staticmethod
    def revoke(db, grant_id: str) -> None:
        result = db.execute("UPDATE decision_grant SET revoked_at=? WHERE id=? AND revoked_at IS NULL", (now(), grant_id))
        if result.rowcount != 1:
            raise DecisionRequestError("Grant không còn hiệu lực.", 409, "grant_conflict")

    def lookup(self, confirmation: str = "", preview: str = "", decision: str = ""):
        with closing(self.connect()) as db:
            return db.execute(
                "SELECT * FROM decision_attempt WHERE confirmation_id=? OR preview_id=? OR id=?",
                (confirmation, preview, decision),
            ).fetchall()

    def reserve(self, db, confirmation: DecisionConfirmation, grant_id: str, snapshot: dict) -> None:
        budget = snapshot["budget"]
        revision = snapshot["profile_revision"]
        grant = self.active(db, revision)
        if grant is None or grant["id"] != grant_id or grant["state"] != "active":
            raise DecisionRequestError("Grant không còn hiệu lực.", 409, "grant_unavailable")
        if snapshot["schema_version"] == 3:
            reserved = {"total_questions": budget["question_count"], "total_body_bytes": budget["request_bytes"]}
        else:
            if self.has_drift(db, snapshot["runtime_fingerprint"]):
                raise DecisionRequestError("Runtime cần được kiểm chứng lại.", 409, "runtime_drift")
            reserved = {"total_prompt_tokens": budget["prompt_exact"], "total_completion_tokens": budget["output_cap"]}
        if any(amount > grant["remaining"][name] for name, amount in reserved.items()):
            raise DecisionRequestError("Không đủ ngân sách Decision.", 409, "budget_exceeded")
        trace = snapshot["trace"]
        db.execute("""
            INSERT INTO decision_attempt
                (id,preview_id,confirmation_id,grant_id,session_id,round_id,prompt_tokens,completion_tokens,pending_snapshot)
            VALUES (?,?,?,?,?,?,?,?,?)
        """, (snapshot["id"], str(confirmation.preview_id), str(confirmation.confirmation_id), grant_id,
              trace["session_id"], trace["round_id"], reserved.get("total_prompt_tokens", 0), reserved.get("total_completion_tokens", 0),
              json_bytes(snapshot)))

    @staticmethod
    def has_drift(db, runtime_fingerprint: str) -> bool:
        return db.execute("""
            SELECT 1 FROM decision_attempt
            WHERE drift=1 AND json_extract(pending_snapshot, '$.runtime_fingerprint')=? LIMIT 1
        """, (runtime_fingerprint,)).fetchone() is not None

    def drifted(self, runtime_fingerprint: str) -> bool:
        with closing(self.connect()) as db:
            return self.has_drift(db, runtime_fingerprint)

    def finish(
        self, decision_id: str, drift: bool = False, *, receipt: tuple[str, str] | None = None,
    ) -> None:
        with self.transaction() as db:
            if receipt is not None:
                db.execute("INSERT INTO decision_receipt VALUES (?,?,?)", (decision_id, *receipt))
            db.execute("UPDATE decision_attempt SET finished=1, drift=max(drift,?) WHERE id=?", (drift, decision_id))

    def reconcile(self, snapshots: DecisionSnapshotStore) -> None:
        """Caller must own worker lock, proving no live writer remains."""
        with closing(self.connect()) as db:
            pending = db.execute("SELECT id,pending_snapshot FROM decision_attempt WHERE finished=0").fetchall()
        for row in pending:
            snapshot = snapshots.read(UUID(row["id"]))
            if snapshot is None:
                snapshot = json.loads(row["pending_snapshot"])
                snapshot.update(dispatch_state="outcome_unknown", adapter_calls=None,
                                error={"code": "dispatch_outcome_unknown", "stage": "dispatch"})
                if snapshot.get("schema_version") == 3:
                    snapshot["answers"] = {
                        question["question_id"]: {"error": "dispatch_outcome_unknown", "result": None,
                                                  "value_source": None, "native_evidence": None}
                        for question in snapshot["questions"]
                    }
                snapshots.create(snapshot)
            self.finish(row["id"], (snapshot.get("error") or {}).get("code") == "runtime_drift")
