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
from .decision import DecisionInput, validate_result
from .qa_fixtures import NPCS, QUESTIONS, seed_session
from .qa_mock import QAMock, SCENARIOS, SYNTHETIC_KEY, EXPERIMENTAL_ENDPOINT
from .decision_profile import DecisionProfileEdit, RuntimeBinding, digest
from .decision_journal import DecisionGrantInput, DecisionConfirmation
from .live_decision import LiveQuestionInput
from .native_decision import NativeProfileEdit, NativeGrantInput, NativeSelection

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
        if (set(manifest) != {"schema_version", "fixture_version", "state", "session_id", "round_id", "npc_roster", "snapshots"}
                or type(manifest["schema_version"]) is not int or manifest["schema_version"] != 2
                or type(manifest["fixture_version"]) is not int or manifest["fixture_version"] != 2
                or manifest["state"] != "READY" or manifest["npc_roster"] != list(NPCS)
                or set(manifest["snapshots"]) != {"v1", "v2", "v3"}):
            raise ValueError("invalid manifest fields")
        for key in ("session_id", "round_id"):
            if str(UUID(manifest[key])) != manifest[key]:
                raise ValueError("invalid fixture ID")
        ids = set()
        for version in (1, 2, 3):
            record = manifest["snapshots"][f"v{version}"]
            if (set(record) != {"id", "schema_version", "sha256"} or record["schema_version"] != version
                    or type(record["schema_version"]) is not int or str(UUID(record["id"])) != record["id"]):
                raise ValueError("invalid snapshot record")
            ids.add(record["id"])
            raw = (QA_DIR / "decision-snapshots" / (record["id"] + ".json")).read_bytes()
            if hashlib.sha256(raw).hexdigest() != record["sha256"]:
                raise ValueError("snapshot content changed")
            snapshot = json.loads(raw)
            if (snapshot["id"] != record["id"] or snapshot["schema_version"] != version
                    or snapshot["trace"]["session_id"] != manifest["session_id"]
                    or snapshot["trace"]["round_id"] != manifest["round_id"]
                    or snapshot["trace"]["npc_id"] != NPCS[0] or snapshot["error"] is not None
                    or snapshot["projection"]["npc_id"] != NPCS[0] or not snapshot["created_at"] or snapshot["adapter_calls"] != 1):
                raise ValueError("inconsistent snapshot")
            common = {"id", "schema_version", "contract_version", "projection_version", "created_at", "trace",
                      "projection", "error", "adapter", "adapter_calls", "latency_ms", "usage"}
            if not common <= snapshot.keys() or snapshot["contract_version"] != 1 or snapshot["projection_version"] != 1:
                raise ValueError("incomplete snapshot")
            if version in (1, 2):
                if not {"question", "result", "value_source"} <= snapshot.keys():
                    raise ValueError("incomplete result")
                if snapshot["question"]["kind"] != "noul" or snapshot["result"] != {"value": 0.25 if version == 2 else 0.5}:
                    raise ValueError("invalid result")
                if snapshot["question"]["question_id"] != ("speak_now" if version == 2 else "qa_seed_noul"):
                    raise ValueError("invalid question identity")
                validate_result(json.dumps(snapshot["result"]), snapshot["question"])
            else:
                answers = snapshot["answers"]
                if (snapshot["questions"] != list(QUESTIONS)
                        or set(answers) != {q["question_id"] for q in QUESTIONS}
                        or any(answer["error"] is not None or not answer["result"] for answer in answers.values())
                        or answers["speak_now"]["result"] != {"value": 0.96}
                        or answers["response_urgency"]["result"] != {"level_id": "high"}):
                    raise ValueError("invalid native answers")
                catalog = NativeSelection(npc_id=NPCS[0], questions=list(QUESTIONS)).resolve()
                for question_id, question in catalog.items():
                    validate_result(json.dumps(answers[question_id]["result"]), question)
        if len(ids) != 3:
            raise ValueError("duplicate snapshot IDs")
        database = QA_DIR / "sessions.sqlite3"
        with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
            session = db.execute("SELECT 1 FROM group_sessions WHERE id=?", (manifest["session_id"],)).fetchone()
            round_row = db.execute("SELECT 1 FROM group_rounds WHERE id=? AND session_id=?", (manifest["round_id"], manifest["session_id"])).fetchone()
            cards = dict(db.execute("SELECT character_id, card FROM group_participants WHERE session_id=?", (manifest["session_id"],)))
            expected_cards = {npc: f"SYNTHETIC_PRIVATE_CARD_{npc.upper()}" for npc in NPCS}
            expected_cards["player"] = None
            events = db.execute("SELECT id, sequence, speaker_id, content FROM group_events WHERE session_id=? AND round_id=? ORDER BY sequence", (manifest["session_id"], manifest["round_id"])).fetchall()
            if not session or not round_row or cards != expected_cards or len(events) != 2:
                raise ValueError("inconsistent session, round, cards or events")
            if [row[1:] for row in events] != [(0, "player", "SYNTHETIC_PUBLIC_EVENT: Mọi người cùng trú mưa."), (1, "ha", "SYNTHETIC_HA_PLAYER_ONLY")]:
                raise ValueError("inconsistent seed events")
            for row, expected in zip(events, (set(NPCS) | {"player"}, {"ha", "player"})):
                observers = {item[0] for item in db.execute("SELECT observer_id FROM group_event_observers WHERE session_id=? AND event_id=?", (manifest["session_id"], row[0]))}
                if observers != expected:
                    raise ValueError("inconsistent event observers")
    except (OSError, ValueError, TypeError, KeyError, sqlite3.Error) as error:
        raise RuntimeError("QA fixture manifest or artifacts are invalid") from error


async def seed_live_snapshots(application, seed):
    """Use the normal dispatch services with a temporary, synthetic-only counter."""
    live = application.state.live_decisions
    native = application.state.native_decisions
    session, round_id = seed["session_id"], seed["round_id"]
    limits = {"max_dispatches": 1, "total_prompt_tokens": 600, "total_completion_tokens": 128}
    edit = DecisionProfileEdit.model_validate({"enabled": True, "expected_revision": None,
        "base_url": EXPERIMENTAL_ENDPOINT, "model": "qa-synthetic", "context_window": 4096,
        "max_output_tokens": 128, "budget_policy": {**limits, "per_input_prompt_tokens": 600,
                                                        "per_input_completion_tokens": 128}})
    old_endpoint = os.environ.get("MAGICAL_ENGINE_DECISION_ALLOWED_BASE_URL")
    original_counter = live.counter
    class SyntheticCounter:
        def __init__(self):
            self.runtime = RuntimeBinding(base_url=EXPERIMENTAL_ENDPOINT, model="qa-synthetic",
                runtime_fingerprint="b" * 64, response_fingerprint="qa-synthetic-runtime",
                counter_executable=QA_DIR, counter_sha256=digest(b"counter"), vocabulary_gguf=QA_DIR,
                vocabulary_sha256=digest(b"vocab"), template_sha256="a" * 64,
                gateway_mode="llama_cpp_qwen_chat", context_window=4096, max_total_output_tokens=128)
        def binding(self, profile):
            return self.runtime
        async def count(self, binding, body):
            return 450
    # Readiness requires files, but the test counter never executes either artifact.
    counter_file = QA_DIR / "synthetic-counter"
    counter_file.write_bytes(b"synthetic")
    counter = SyntheticCounter()
    counter.runtime.counter_executable = counter_file
    counter.runtime.vocabulary_gguf = counter_file
    live.counter = counter
    os.environ["MAGICAL_ENGINE_DECISION_ALLOWED_BASE_URL"] = EXPERIMENTAL_ENDPOINT
    try:
        profile = live.save_profile(edit)["profile"]
        live.issue_grant(DecisionGrantInput(**limits, profile_revision=profile["revision"], expected_grant_id=None))
        pre = await live.preview(session, round_id, LiveQuestionInput(npc_id="khanh", question_id="speak_now", question_version=1))
        if not pre["ready"]:
            raise RuntimeError(f"Synthetic experimental preview unavailable: {pre['reasons']}")
        v2 = await live.confirm(session, round_id, DecisionConfirmation(preview_id=pre["preview_id"], confirmation_id=uuid4()))
    finally:
        live.counter = original_counter
        if old_endpoint is None:
            os.environ.pop("MAGICAL_ENGINE_DECISION_ALLOWED_BASE_URL", None)
        else:
            os.environ["MAGICAL_ENGINE_DECISION_ALLOWED_BASE_URL"] = old_endpoint
    native_limits = {"max_dispatches": 1, "total_questions": 3, "total_body_bytes": 65000}
    profile = native.save_profile(NativeProfileEdit.model_validate({"enabled": True, "model": "typesafe/jev-1.13",
        "provider_slug": "typesafe", "returned_models": ["typesafe/jev-1.13-20260917"],
        "returned_provider": "TypeSafe", "route_approved": True, "expected_revision": None,
        "budget_policy": {"max_dispatches": 2, "total_questions": 5,
                          "total_body_bytes": 65000, "max_body_bytes": 32000}}))["profile"]
    grant = native.issue_grant(NativeGrantInput(**native_limits, profile_revision=profile["revision"], expected_grant_id=None))
    pre = native.preview(session, round_id, NativeSelection(npc_id="khanh", questions=QUESTIONS))
    if not pre["ready"]:
        raise RuntimeError(f"Synthetic native preview unavailable: {pre['reasons']}")
    v3 = await native.confirm(session, round_id, DecisionConfirmation(preview_id=pre["preview_id"], confirmation_id=uuid4()))
    native.revoke(grant["id"])
    return v2, v3


def prepare_fixture():
    path = QA_DIR / MANIFEST
    if not path.exists():
        if any(entry.name != MARKER for entry in QA_DIR.iterdir()):
            raise RuntimeError("QA data exists without a fixture manifest")
        write_manifest({"schema_version": 2, "fixture_version": 2, "state": "INITIALIZING",
                        "session_id": None, "round_id": None, "npc_roster": list(NPCS), "snapshots": {}})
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
    return revision


def prepare_marker():
    marker = QA_DIR / MARKER
    if not marker.exists():
        if any(QA_DIR.iterdir()):
            raise RuntimeError("An unmarked QA directory must be empty")
        marker.write_text("synthetic QA data only\n", encoding="utf-8")
    elif marker.read_text(encoding="utf-8") != "synthetic QA data only\n":
        raise RuntimeError("QA directory marker is invalid")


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
                    v2, v3 = await seed_live_snapshots(application, seed)
                    snapshots = {}
                    for version, item in enumerate((snapshot, v2, v3), 1):
                        path = QA_DIR / "decision-snapshots" / (item["id"] + ".json")
                        snapshots[f"v{version}"] = {"id": item["id"], "schema_version": version,
                                                       "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
                        sync_path(path)
                    manifest = {"schema_version": 2, "fixture_version": 2, "state": "READY",
                                "session_id": seed["session_id"], "round_id": seed["round_id"],
                                "npc_roster": list(NPCS), "snapshots": snapshots}
                    validate_fixture(manifest)
                    sync_path(QA_DIR / "sessions.sqlite3")
                    sync_path(QA_DIR / "decision-snapshots")
                    sync_path(QA_DIR)
                    write_manifest(manifest)
                finally:
                    mock.initializing = False
            application.state.qa_seed = {key: manifest[key] for key in ("session_id", "round_id", "snapshots")}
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
                                     "roleplay_mock_dispatches": mock.roleplay_mock_dispatches,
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
        prepare_marker()
        for key in KEY_NAMES:
            os.environ[key] = SYNTHETIC_KEY
        app = make_app(revision)
        uvicorn.run(app, host="127.0.0.1", port=8144, proxy_headers=False)
    finally:
        os.close(directory_fd)


if __name__ == "__main__":
    main()
