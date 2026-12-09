"""Dedicated local mock QA server. This is not a public deployment entrypoint."""
import fcntl
import hashlib
import json
import os
import pwd
import re
import stat
import sqlite3
import subprocess
from tempfile import NamedTemporaryFile
from uuid import UUID, uuid4
from contextlib import asynccontextmanager, closing
from pathlib import Path

import httpx
import uvicorn
from fastapi import HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict

from .api import ROOT, create_app
from .decision import DecisionInput
from .qa_fixtures import NPCS, seed_session
from .qa_mock import QAMock, SCENARIOS, SYNTHETIC_KEY

QA_DIR = ROOT / ".qa-data"
KEY_NAMES = ("OPENROUTER_API_KEY", "MAGICAL_ENGINE_API_KEY", "MAGICAL_ENGINE_DECISION_API_KEY")
MARKER = ".magical-engine-qa-isolated"
MANIFEST = "fixture-manifest.json"


def sync_path(path):
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write_manifest(value):
    with NamedTemporaryFile(dir=QA_DIR, delete=False) as temporary:
        name = temporary.name
        try:
            temporary.write((json.dumps(value, ensure_ascii=False) + "\n").encode())
            temporary.flush()
            os.fsync(temporary.fileno())
            os.replace(name, QA_DIR / MANIFEST)
            sync_path(QA_DIR)
        finally:
            Path(name).unlink(missing_ok=True)


def validate_fixture(manifest):
    try:
        if (set(manifest) != {"schema_version", "fixture_version", "state", "session_id", "round_id", "npc_roster", "snapshot_v1"}
                or type(manifest["schema_version"]) is not int or manifest["schema_version"] != 1
                or type(manifest["fixture_version"]) is not int or manifest["fixture_version"] != 1
                or manifest["state"] != "READY" or manifest["npc_roster"] != list(NPCS)):
            raise ValueError("invalid manifest fields")
        for key in ("session_id", "round_id", "snapshot_v1"):
            if str(UUID(manifest[key])) != manifest[key]:
                raise ValueError("invalid fixture ID")
        database = QA_DIR / "sessions.sqlite3"
        snapshot_path = QA_DIR / "decision-snapshots" / (manifest["snapshot_v1"] + ".json")
        if not database.is_file() or not snapshot_path.is_file():
            raise ValueError("missing fixture artifact")
        snapshot = json.loads(snapshot_path.read_text(encoding="utf-8"))
        if (snapshot["id"] != manifest["snapshot_v1"] or snapshot["schema_version"] != 1
                or snapshot["trace"]["session_id"] != manifest["session_id"]
                or snapshot["trace"]["round_id"] != manifest["round_id"]
                or snapshot["trace"]["npc_id"] != NPCS[0] or snapshot["error"] is not None):
            raise ValueError("inconsistent snapshot")
        with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
            session = db.execute("SELECT 1 FROM group_sessions WHERE id=?", (manifest["session_id"],)).fetchone()
            round_row = db.execute("SELECT 1 FROM group_rounds WHERE id=? AND session_id=?", (manifest["round_id"], manifest["session_id"])).fetchone()
            roster = {row[0] for row in db.execute("SELECT character_id FROM group_participants WHERE session_id=?", (manifest["session_id"],))}
            if not session or not round_row or roster != set(NPCS) | {"player"}:
                raise ValueError("inconsistent session, round or roster")
    except (OSError, ValueError, TypeError, KeyError, sqlite3.Error) as error:
        raise RuntimeError("QA fixture manifest or artifacts are invalid") from error


def prepare_fixture():
    path = QA_DIR / MANIFEST
    if not path.exists():
        if any(entry.name != MARKER for entry in QA_DIR.iterdir()):
            raise RuntimeError("QA data exists without a fixture manifest")
        write_manifest({"schema_version": 1, "fixture_version": 1, "state": "INITIALIZING",
                        "session_id": None, "round_id": None, "npc_roster": list(NPCS), "snapshot_v1": None})
        return None
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
        validate_fixture(manifest)
    except (OSError, ValueError, TypeError) as error:
        raise RuntimeError("QA fixture manifest or artifacts are invalid") from error
    return manifest


def check_prerequisites():
    if os.geteuid() != pwd.getpwnam("medeveloper").pw_uid:
        raise RuntimeError("QA must run as medeveloper")
    if os.environ.get("ME_QA_DATA_DIR") != str(QA_DIR):
        raise RuntimeError("ME_QA_DATA_DIR must name the dedicated QA directory")
    revision = os.environ.get("ME_QA_REVISION", "")
    if not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise RuntimeError("ME_QA_REVISION must be the reviewed full commit SHA")
    try:
        head = subprocess.run(["git", "rev-parse", "--verify", "HEAD"], cwd=ROOT, check=True,
                              capture_output=True, text=True, timeout=10).stdout.strip()
        status = subprocess.run(["git", "--no-optional-locks", "status", "--porcelain", "--untracked-files=all"],
                                cwd=ROOT, check=True, capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError) as error:
        raise RuntimeError("Cannot attest Git revision and working tree") from error
    if head != revision:
        raise RuntimeError("QA revision does not match Git HEAD")
    if status:
        raise RuntimeError("QA working tree is dirty")
    if any(os.environ.get(key) not in (None, "", SYNTHETIC_KEY) for key in KEY_NAMES):
        raise RuntimeError("Remove non-synthetic inference credentials from the environment")
    if QA_DIR.is_symlink() or not QA_DIR.is_dir() or QA_DIR.resolve() != QA_DIR:
        raise RuntimeError("Create the dedicated QA directory without symlinks")
    info = QA_DIR.stat()
    if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
        raise RuntimeError("QA directory must be owned by medeveloper and mode 0700")
    for path in QA_DIR.rglob("*"):
        if path.is_symlink() or path.stat().st_uid != os.geteuid():
            raise RuntimeError("QA data must contain only owned, non-symlink files")
        if not (path.is_dir() or path.is_file()):
            raise RuntimeError("QA data contains an unsupported filesystem entry")
        if path.is_file() and path.stat().st_nlink != 1:
            raise RuntimeError("QA data must not contain hard-linked files")
    marker = QA_DIR / MARKER
    if not marker.exists():
        if any(QA_DIR.iterdir()):
            raise RuntimeError("An unmarked QA directory must be empty")
        marker.write_text("synthetic QA data only\n", encoding="utf-8")
    elif marker.read_text(encoding="utf-8") != "synthetic QA data only\n":
        raise RuntimeError("QA directory marker is invalid")
    return revision


class Scenario(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scenario: str


def make_app(revision: str):
    mock = QAMock()
    app = create_app(QA_DIR, httpx.MockTransport(mock), additional_hosts=(), permitted_origins=())
    instance_id = str(uuid4())
    original_lifespan = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(application):
        manifest = prepare_fixture()
        async with original_lifespan(application):
            if manifest is None:
                mock.initializing = True
                try:
                    seed = seed_session(application.state.engine)
                    snapshot = await application.state.decisions.evaluate(
                        seed["session_id"], seed["round_id"], DecisionInput.model_validate({
                            "npc_id": "khanh", "fixture": "complete", "question": {
                                "kind": "noul", "question_id": "qa_seed_noul", "text": "Nên lên tiếng?",
                                "zero_label": "Chờ", "one_label": "Nói",
                            },
                        }),
                    )
                    seed["snapshot_v1"] = snapshot["id"]
                    manifest = {"schema_version": 1, "fixture_version": 1, "state": "READY",
                                "session_id": seed["session_id"], "round_id": seed["round_id"],
                                "npc_roster": list(NPCS), "snapshot_v1": seed["snapshot_v1"]}
                    validate_fixture(manifest)
                    sync_path(QA_DIR / "sessions.sqlite3")
                    sync_path(QA_DIR / "decision-snapshots" / (seed["snapshot_v1"] + ".json"))
                    sync_path(QA_DIR / "decision-snapshots")
                    sync_path(QA_DIR)
                    write_manifest(manifest)
                finally:
                    mock.initializing = False
            application.state.qa_seed = {key: manifest[key] for key in ("session_id", "round_id", "snapshot_v1")}
            application.state.qa_seed["seeded"] = True
            yield

    app.router.lifespan_context = lifespan

    @app.middleware("http")
    async def disable_experimental(request, call_next):
        path = request.url.path
        if (path in {"/api/decision-inference", "/api/decision-grant"}
                or path.startswith("/api/decision-grant/")
                or path.endswith(("/live-decision-preview", "/live-decisions"))):
            return JSONResponse({"detail": "Experimental inference is disabled in QA."}, status_code=403)
        return await call_next(request)

    @app.get("/api/qa/status")
    async def status():
        index = ROOT / "frontend" / "dist" / "index.html"
        asset_identity = hashlib.sha256(index.read_bytes()).hexdigest() if index.is_file() else None
        return {"mode": "MOCK", "declared_revision": revision, "frontend_index_sha256": asset_identity,
                "fixture": mock.scenario, "scenarios": SCENARIOS, "seeded_session": app.state.qa_seed,
                "transport_mode": "MockTransport only; no network fallback", "runtime_instance_id": instance_id,
                "process_counters": {"initialization_mock_dispatches": mock.initialization_dispatches,
                                     "interactive_mock_dispatches": mock.mock_dispatches,
                                     "mock_dispatches": mock.mock_dispatches,
                                     "rejected_requests": mock.rejected_requests},
                "historical_dispatch_totals": None, "data_isolation": "dedicated QA directory"}

    @app.put("/api/qa/scenario")
    async def scenario(input: Scenario):
        try:
            mock.select(input.scenario)
        except ValueError:
            raise HTTPException(status_code=422, detail="Unknown QA scenario") from None
        return {"fixture": mock.scenario}

    return app


def main():
    # The advisory lock is held for the entire process, preventing duplicate launchers.
    revision = check_prerequisites()
    directory_fd = os.open(QA_DIR, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(directory_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("QA launcher is already running") from None
        for key in KEY_NAMES:
            os.environ[key] = SYNTHETIC_KEY
        app = make_app(revision)
        uvicorn.run(app, host="127.0.0.1", port=8144, proxy_headers=False)
    finally:
        os.close(directory_fd)


if __name__ == "__main__":
    main()
