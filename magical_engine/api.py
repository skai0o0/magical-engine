import json
import logging
import os
import sqlite3
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import aclosing, asynccontextmanager
from pathlib import Path
import re
from urllib.parse import urlsplit
from typing import Annotated, Literal
from uuid import UUID

import httpx
from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Discriminator, Field, Tag, model_validator
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.staticfiles import StaticFiles

from .config import ConfigStore, ProviderConfig
from .contracts import InferenceError
from .core import GROUP_REGENERATE_UNAVAILABLE, LocalError, Roleplay
from .decision import DecisionFoundation, DecisionInput, DecisionRequestError, unique_json_keys
from .decision_routes import LiveDebug, NativeDebug, router as decision_router
from .inference import OpenAICompatible, OpenRouter
from .live_decision import LiveDecisions
from .native_decision import NativeDecisions
from .scheduler import Scheduler
from .storage import BaselineStore, DecisionSnapshotStore, SessionStore
from .visibility import session_view

ROOT = Path(__file__).resolve().parent.parent
HistoryView = Literal["player", "authoritative"]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class NewSession(Input):
    world_id: str
    npc_id: str


class NewGroupSession(Input):
    mode: Literal["group"]
    world_id: str
    npc_ids: list[str]


def session_mode(value) -> str:
    if isinstance(value, NewGroupSession) or (isinstance(value, dict) and value.get("mode") == "group"):
        return "group"
    return "solo"


SessionInput = Annotated[
    Annotated[NewSession, Tag("solo")] | Annotated[NewGroupSession, Tag("group")],
    Discriminator(session_mode),
]


class CardEdit(Input):
    card: str = Field(min_length=1)


class ContextEdit(Input):
    system_prompt: str | None = None
    character_card: str | None = Field(default=None, min_length=1)
    user_persona: str | None = Field(default=None, min_length=1)
    world_context: str | None = None
    scenario: str | None = None


class TurnInput(Input):
    text: str | None = None
    regenerate_id: UUID | None = None

    @model_validator(mode="after")
    def one_action(self):
        if (self.text is None) == (self.regenerate_id is None):
            raise ValueError("Chọn gửi tin hoặc tạo lại phản hồi.")
        return self


class GenerationModeEdit(Input):
    mode: Literal["batch", "sequential"]
    context_mode: Literal["full", "isolated"] = "full"


class RoundInput(Input):
    text: str
    observer_ids: list[str] | None = None


class SpeakerInput(Input):
    speaker_id: str
    observer_ids: list[str] | None = None


class Approval(Input):
    turn_id: UUID
    comment: str = Field(min_length=1)


def get_engine(request: Request) -> Roleplay:
    return request.app.state.engine


def get_debug_decisions(request: Request, view: HistoryView = "player") -> DecisionFoundation:
    if view != "authoritative":
        raise LocalError("Không tìm thấy dữ liệu Decision.", 404)
    return request.app.state.decisions


DebugDecisions = Annotated[DecisionFoundation, Depends(get_debug_decisions)]


def turn_response(source: AsyncGenerator[dict, None], group_mode: str | None = None) -> StreamingResponse:
    async def stream() -> AsyncIterator[str]:
        try:
            async with aclosing(source) as events:
                async for event in events:
                    yield json.dumps(event, ensure_ascii=False) + "\n"
        except (LocalError, InferenceError, OSError, sqlite3.Error) as error:
            if isinstance(error, (OSError, sqlite3.Error)):
                message = ("Không thể đọc hoặc ghi dữ liệu của phiên." if group_mode else
                           "Không thể lưu lượt vào phiên.")
            else:
                message = str(error)
            event = {"type": "error", "message": message}
            if group_mode:
                event.update(stage="preflight", code=f"{group_mode}_preflight_failed", api_calls=0)
            yield json.dumps(event) + "\n"

    return StreamingResponse(stream(), media_type="application/x-ndjson")


def validate_access_config(hosts: tuple[str, ...], origins: tuple[str, ...]) -> None:
    hostname = re.compile(r"(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*$")
    for host in hosts:
        if not isinstance(host, str) or not hostname.fullmatch(host):
            raise ValueError("Invalid configured host")
    for origin in origins:
        if not isinstance(origin, str):
            raise ValueError("Invalid configured origin")
        try:
            parts = urlsplit(origin)
            port = parts.port
        except ValueError:
            raise ValueError("Invalid configured origin") from None
        if (parts.scheme not in ("http", "https") or not parts.hostname
                or not hostname.fullmatch(parts.hostname) or parts.username is not None
                or parts.password is not None or parts.path or parts.query or parts.fragment
                or parts.hostname not in hosts
                or origin != f"{parts.scheme}://{parts.hostname}" + (f":{port}" if port else "")):
            raise ValueError("Invalid configured origin")


def create_app(
    data_dir: Path = ROOT / ".local", transport: httpx.AsyncBaseTransport | None = None,
    *, additional_hosts: tuple[str, ...] | None = None, permitted_origins: tuple[str, ...] | None = None,
) -> FastAPI:
    def configured(name: str) -> tuple[str, ...]:
        value = os.environ.get(name, "")
        return tuple(value.split(",")) if value else ()

    if additional_hosts is None:
        additional_hosts = configured("ME_ADDITIONAL_HOSTS")
    if permitted_origins is None:
        permitted_origins = configured("ME_PERMITTED_ORIGINS")
    validate_access_config(additional_hosts, permitted_origins)
    @asynccontextmanager
    async def lifespan(application: FastAPI):
        world = json.loads((ROOT / "data" / "campus.json").read_text(encoding="utf-8"))
        group_setup = json.loads((ROOT / "data" / "campus_group.json").read_text(encoding="utf-8"))
        system_prompt = (ROOT / "data" / "system_prompt.txt").read_text(encoding="utf-8")
        group_prompt = (ROOT / "data" / "group_system_prompt.txt").read_text(encoding="utf-8")
        # HTTP log lines contain complete endpoint URLs. Never log outbound requests.
        logging.getLogger("httpx").setLevel(logging.WARNING)
        logging.getLogger("httpcore").setLevel(logging.WARNING)
        async with httpx.AsyncClient(transport=transport, trust_env=False) as client:
            application.state.engine = Roleplay(
                world, system_prompt, SessionStore(data_dir / "sessions.sqlite3"),
                BaselineStore(data_dir / "baselines"), ConfigStore(data_dir / "inference.json"),
                {"openai-compatible": OpenAICompatible(client), "openrouter": OpenRouter(client)},
                group_setup, group_prompt,
            )
            application.state.decisions = DecisionFoundation(
                application.state.engine, DecisionSnapshotStore(data_dir / "decision-snapshots"),
            )
            application.state.live_decisions = LiveDecisions(data_dir, application.state.decisions, client)
            application.state.native_decisions = NativeDecisions(data_dir, application.state.decisions, client)
            application.state.scheduler = Scheduler(
                application.state.native_decisions, mock_transport=type(transport) is httpx.MockTransport,
            )
            yield

    app = FastAPI(title="Magical Engine · L3.3.2", lifespan=lifespan)
    app.include_router(decision_router)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", *additional_hosts])

    @app.middleware("http")
    async def local_origin(request: Request, call_next):
        origin = request.headers.get("origin")
        if (origin and not (re.fullmatch(r"(?:localhost|127\.0\.0\.1)(?::[0-9]{1,5})?", request.headers.get("host", ""))
                            and origin == f"http://{request.headers.get('host')}")
                and not (origin in permitted_origins
                         and urlsplit(origin).netloc == request.headers.get("host", ""))):
            return JSONResponse({"detail": "Origin không thuộc giao diện local."}, 403)
        response = await call_next(request)
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(LocalError)
    async def local_error(_request: Request, error: LocalError):
        return JSONResponse({"detail": str(error)}, error.status)

    @app.exception_handler(DecisionRequestError)
    async def decision_error(_request: Request, error: DecisionRequestError):
        return JSONResponse({"detail": str(error), "code": error.code, "adapter_calls": 0}, error.status)

    @app.exception_handler(RequestValidationError)
    async def invalid_input(request: Request, error: RequestValidationError):
        if request.url.path.endswith(("/decisions", "/live-decisions", "/live-decision-preview")):
            return JSONResponse({"detail": "Câu hỏi hoặc dữ liệu Decision không hợp lệ.",
                                 "code": "invalid_request", "adapter_calls": 0}, 422)
        # Keep offending values and Pydantic input out of the response and logs.
        fields = set()
        for item in error.errors():
            if item["type"] == "extra_forbidden":
                continue
            path = item["loc"][1:]
            if request.url.path == "/api/sessions" and path and path[0] in ("solo", "group"):
                path = path[1:]
            fields.add(".".join(part for part in path if isinstance(part, str)))
        labels = ", ".join(sorted(fields - {""}))
        detail = "Dữ liệu không hợp lệ" + (f" ({labels})." if labels else ".")
        return JSONResponse({"detail": detail}, 422)

    @app.exception_handler(sqlite3.Error)
    @app.exception_handler(OSError)
    async def local_storage_error(_request: Request, _error: Exception):
        return JSONResponse({"detail": "Không thể đọc hoặc ghi dữ liệu cục bộ."}, 500)

    @app.get("/api/worlds")
    async def list_worlds(request: Request):
        world = get_engine(request).world
        return [{"id": world["id"], "name": world["name"], "summary": world["summary"],
                 "npcs": [{"id": npc_id, "name": npc["name"], "summary": npc["summary"]}
                          for npc_id, npc in world["npcs"].items()]}]

    @app.get("/api/config")
    async def read_config(request: Request):
        config_store = get_engine(request).config
        try:
            config = config_store.load()
        except (OSError, ValueError):
            raise LocalError("Không đọc được cấu hình inference cục bộ.", 500) from None
        return {
            "settings": config.model_dump() if config else None,
            "key_available": {name: bool(config_store.key(name)) for name in
                              ("openrouter", "openai-compatible")},
        }

    @app.put("/api/config")
    async def save_config(request: Request, config: ProviderConfig):
        try:
            get_engine(request).config.save(config)
        except ValueError:
            raise LocalError("Hãy giữ API key trong biến môi trường phía server.") from None
        return await read_config(request)

    @app.get("/api/sessions")
    async def list_sessions(request: Request):
        return get_engine(request).list_sessions()

    @app.get("/api/context-defaults")
    async def context_defaults(request: Request, mode: Literal["solo", "group"] = "solo"):
        engine = get_engine(request)
        return {"system_prompt": engine.default_group_prompt if mode == "group" else engine.default_system_prompt}

    @app.post("/api/sessions", status_code=201)
    async def new_session(request: Request, input: SessionInput):
        engine = get_engine(request)
        if isinstance(input, NewGroupSession):
            return engine.create_group(input.world_id, input.npc_ids)
        return engine.create_session(input.world_id, input.npc_id)

    @app.get("/api/sessions/{session_id}")
    async def read_session(request: Request, session_id: UUID, view: HistoryView = "player"):
        return session_view(get_engine(request).get_session(str(session_id)), authoritative=view == "authoritative")

    @app.put("/api/sessions/{session_id}/context")
    async def edit_context(request: Request, session_id: UUID, input: ContextEdit, view: HistoryView = "player"):
        session = get_engine(request).save_context(str(session_id), input.model_dump(exclude_none=True))
        return session_view(session, authoritative=view == "authoritative")

    @app.put("/api/sessions/{session_id}/characters/{character_id}/card")
    async def edit_card(request: Request, session_id: UUID, character_id: str, input: CardEdit):
        return get_engine(request).save_group_card(str(session_id), character_id, input.card)

    @app.get("/api/sessions/{session_id}/generations/{generation_id}")
    async def read_generation(
        request: Request, session_id: UUID, generation_id: UUID, view: HistoryView = "player",
    ):
        return get_engine(request).get_generation(
            str(session_id), str(generation_id), authoritative=view == "authoritative",
        )

    @app.get("/api/sessions/{session_id}/rounds/{round_id}/context-preview")
    async def preview_character_context(
        request: Request, session_id: UUID, round_id: UUID, speaker_id: str, view: HistoryView = "player",
    ):
        if view != "authoritative":
            raise LocalError("Preview context riêng chỉ khả dụng trong chế độ debug.", 403)
        return get_engine(request).preview_character_context(str(session_id), str(round_id), speaker_id)

    @app.get("/api/sessions/{session_id}/rounds/{round_id}/decision-context")
    async def preview_decision_context(session_id: UUID, round_id: UUID, npc_id: str, decisions: DebugDecisions):
        projection, _ = decisions.context(str(session_id), str(round_id), npc_id)
        return projection

    @app.post("/api/sessions/{session_id}/rounds/{round_id}/decisions")
    async def evaluate_decision(
        request: Request, session_id: UUID, round_id: UUID, input: DecisionInput, decisions: DebugDecisions,
    ):
        try:
            json.loads(await request.body(), object_pairs_hook=unique_json_keys)
        except ValueError:
            raise DecisionRequestError("Câu hỏi hoặc dữ liệu Decision không hợp lệ.") from None
        return await decisions.evaluate(str(session_id), str(round_id), input)

    @app.get("/api/sessions/{session_id}/rounds/{round_id}/decisions")
    async def list_decisions(session_id: UUID, round_id: UUID, npc_id: str, live: LiveDebug, native: NativeDebug):
        native.reconcile()
        return live.history(str(session_id), str(round_id), npc_id)

    @app.get("/api/sessions/{session_id}/decisions/{decision_id}")
    async def read_decision(session_id: UUID, decision_id: UUID, live: LiveDebug, native: NativeDebug):
        snapshot = native.snapshots.read(decision_id)
        service = native if (snapshot and snapshot.get("schema_version") == 3
                             or native.journal.lookup(decision=str(decision_id))) else live
        result = service.read(str(session_id), decision_id)
        return JSONResponse(result, status_code=202 if result.get("status") == "pending" else 200)

    @app.put("/api/sessions/{session_id}/generation-mode")
    async def edit_generation_mode(
        request: Request, session_id: UUID, input: GenerationModeEdit, view: HistoryView = "player",
    ):
        return session_view(
            get_engine(request).set_generation_mode(str(session_id), input.mode, input.context_mode),
            authoritative=view == "authoritative",
        )

    @app.post("/api/sessions/{session_id}/rounds", status_code=201)
    async def open_round(request: Request, session_id: UUID, input: RoundInput, view: HistoryView = "player"):
        return session_view(
            get_engine(request).open_round(str(session_id), input.text, input.observer_ids),
            authoritative=view == "authoritative",
        )

    @app.post("/api/sessions/{session_id}/rounds/{round_id}/close")
    async def close_round(request: Request, session_id: UUID, round_id: UUID, view: HistoryView = "player"):
        return session_view(
            get_engine(request).close_round(str(session_id), str(round_id)), authoritative=view == "authoritative",
        )

    @app.post("/api/sessions/{session_id}/rounds/{round_id}/generations", response_class=StreamingResponse)
    async def generate_sequential(
        request: Request, session_id: UUID, round_id: UUID, input: SpeakerInput, view: HistoryView = "player",
    ):
        engine = get_engine(request)
        engine.check_idle(str(session_id))
        return turn_response(engine.run_sequential_turn(
            str(session_id), str(round_id), input.speaker_id, input.observer_ids, authoritative=view == "authoritative",
        ), "sequential")

    @app.post("/api/sessions/{session_id}/turns", response_class=StreamingResponse)
    async def send_turn(request: Request, session_id: UUID, input: TurnInput):
        engine = get_engine(request)
        mode = engine.sessions.group_generation_mode(str(session_id))
        if mode is not None:
            if input.regenerate_id is not None:
                raise LocalError(GROUP_REGENERATE_UNAVAILABLE, 409)
            engine.check_idle(str(session_id))
            if mode == "sequential":
                raise LocalError("Phiên này đang ở chế độ Sequential. Hãy mở Round để chọn NPC.", 409)
        regenerate = str(input.regenerate_id) if input.regenerate_id else None
        return turn_response(engine.run_turn(str(session_id), input.text, regenerate), mode)

    @app.get("/api/baselines")
    async def list_baselines(request: Request):
        return get_engine(request).baselines.list()

    @app.post("/api/sessions/{session_id}/baselines", status_code=201)
    async def approve_baseline(request: Request, session_id: UUID, input: Approval):
        return get_engine(request).approve(str(session_id), str(input.turn_id), input.comment)

    @app.get("/api/baselines/{baseline_id}")
    async def export_baseline(request: Request, baseline_id: UUID):
        path = get_engine(request).baselines.path(baseline_id)
        if not path.is_file():
            raise LocalError("Không tìm thấy Golden Baseline.", 404)
        return FileResponse(path, media_type="application/json", filename=path.name)

    frontend = ROOT / "frontend" / "dist"
    app.mount("/assets", StaticFiles(directory=frontend / "assets", check_dir=False), name="assets")

    @app.get("/", include_in_schema=False)
    async def index():
        path = frontend / "index.html"
        if not path.is_file():
            return PlainTextResponse("Chưa build giao diện. Xem hướng dẫn trong README.md.", 503)
        return FileResponse(path)

    return app


app = create_app()
