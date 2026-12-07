import sqlite3
from collections.abc import AsyncIterator
from contextlib import aclosing
from datetime import UTC, datetime
from time import perf_counter
from uuid import uuid4

from . import __version__
from .batch import BatchOutputError, assemble_group, parse_batch
from .config import ConfigStore
from .context import assemble, estimate_input, world_layers
from .contracts import InferenceError, InferenceProvider
from .storage import BaselineStore, SessionStore

INLINE_REASONING_MARKERS = ("<think>", "<|channel>thought", "<|channel|>analysis")
GROUP_REGENERATE_UNAVAILABLE = "L2.2 chưa hỗ trợ tạo lại phản hồi của phiên nhóm."


def now() -> str:
    return datetime.now(UTC).isoformat()


def contains_secret(value, secrets: tuple[str, ...]) -> bool:
    if isinstance(value, str):
        return any(secret in value for secret in secrets)
    if isinstance(value, dict):
        return any(contains_secret(item, secrets) for item in value.values())
    if isinstance(value, list):
        return any(contains_secret(item, secrets) for item in value)
    return False


class LocalError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


class Roleplay:
    def __init__(
        self, world: dict, default_system_prompt: str, sessions: SessionStore, baselines: BaselineStore,
        config: ConfigStore, providers: dict[str, InferenceProvider], group_setup: dict,
        default_group_prompt: str,
    ):
        self.world = world
        self.group_setup = group_setup
        self.default_group_prompt = default_group_prompt
        self.default_system_prompt = default_system_prompt
        self.sessions = sessions
        self.baselines = baselines
        self.config = config
        self.providers = providers
        self.active_sessions: set[str] = set()

    def create_session(self, world_id: str, npc_id: str) -> dict:
        npc = self.world["npcs"].get(npc_id)
        if world_id != self.world["id"] or not npc:
            raise LocalError("Không tìm thấy thế giới hoặc NPC.", 404)
        context = {
            "system_prompt": self.default_system_prompt,
            "character_card": npc["card"],
            "user_persona": self.world["user_persona"],
            **world_layers(self.world, npc),
        }
        session = {"id": str(uuid4()), "world_id": world_id, "npc_id": npc_id,
                   "created_at": now(), "context": context}
        self.sessions.create(session)
        return {**session, "turns": []}

    def create_group(self, world_id: str, npc_ids: list[str]) -> dict:
        if world_id != self.world["id"] or world_id != self.group_setup["world_id"]:
            raise LocalError("Không tìm thấy thế giới cho phiên nhóm.", 404)
        if len(npc_ids) < 2 or len(set(npc_ids)) != len(npc_ids) or "player" in npc_ids:
            raise LocalError("Chọn ít nhất hai NPC khác nhau cho phiên nhóm.", 422)
        npcs = self.world["npcs"]
        cards = self.group_setup["cards"]
        if any(npc_id not in npcs or npc_id not in cards for npc_id in npc_ids):
            raise LocalError("Không tìm thấy NPC trong thế giới của phiên nhóm.", 404)
        participants = [
            {"character_id": "player", "name": self.group_setup["player_name"], "card": None},
            *({"character_id": npc_id, "name": npcs[npc_id]["name"], "card": cards[npc_id]}
              for npc_id in npc_ids),
        ]
        context = {
            "system_prompt": self.default_group_prompt,
            "user_persona": self.world["user_persona"],
            "world_context": "\n\n".join((self.world["description"], *self.world["locations"])),
            "scenario": self.group_scenario(participants),
        }
        session = {"id": str(uuid4()), "world_id": world_id, "created_at": now(), "mode": "group",
                   "context": context, "participants": participants, "rounds": [],
                   "uses_solo_prompt": False}
        self.sessions.create_group(session)
        return session

    def group_scenario(self, participants: list[dict]) -> str:
        names = ", ".join(member["name"] for member in participants)
        return f"{self.group_setup['scenario_body']} Những người có mặt dưới mái hiên: {names}."

    def list_sessions(self) -> list[dict]:
        return sorted(self.sessions.list() + self.sessions.list_groups(),
                      key=lambda session: session["created_at"], reverse=True)

    def get_session(self, session_id: str) -> dict:
        session = self.sessions.get(session_id)
        if not session:
            group = self.sessions.get_group(session_id)
            if group is None:
                raise LocalError("Không tìm thấy phiên.", 404)
            context = group["context"]
            if context["scenario"] == self.group_setup["scenario"]:
                context["scenario"] = self.group_scenario(group["participants"])
            group["uses_solo_prompt"] = context["system_prompt"] == self.default_system_prompt
            return group
        context = session["context"]
        if "scenario" not in context:
            # Split only the known, unedited default from older sessions.
            npc = self.world["npcs"].get(session["npc_id"])
            defaults = world_layers(self.world, npc) if npc and session["world_id"] == self.world["id"] else None
            if defaults and context["world_context"] == "\n\n".join(defaults.values()):
                context.update(defaults)
            else:
                context["scenario"] = ""
        return session

    def save_context(self, session_id: str, changes: dict) -> dict:
        self.check_idle(session_id)
        session = self.get_session(session_id)
        self.check_secrets(changes)
        if session.get("mode") == "group":
            if "character_card" in changes:
                raise LocalError("Hãy chỉnh Character Card theo từng NPC trong phiên nhóm.", 422)
            self.sessions.save_group_context(session_id, changes)
            return self.get_session(session_id)
        session["context"].update(changes)
        self.sessions.save_context(session_id, session["context"])
        return session

    def save_group_card(self, session_id: str, character_id: str, card: str) -> dict:
        self.check_idle(session_id)
        self.check_secrets(card)
        if not self.sessions.save_group_card(session_id, character_id, card):
            raise LocalError("Không tìm thấy NPC trong phiên nhóm.", 404)
        return {"character_id": character_id, "card": card}

    def get_generation(self, session_id: str, generation_id: str) -> dict:
        generation = self.sessions.get_group_generation(session_id, generation_id)
        if generation is None:
            raise LocalError("Không tìm thấy Generation trong phiên.", 404)
        return generation

    def check_idle(self, session_id: str) -> None:
        if session_id in self.active_sessions:
            raise LocalError("Phiên đang xử lý một lượt. Hãy chờ phản hồi.", 409)

    def check_secrets(self, value) -> None:
        if contains_secret(value, self.config.secrets()):
            raise LocalError("Nội dung chứa thông tin xác thực phía server.")

    async def run_turn(
        self, session_id: str, user_input: str | None, regenerate_id: str | None
    ) -> AsyncIterator[dict]:
        self.check_idle(session_id)
        self.active_sessions.add(session_id)
        try:
            async with aclosing(self._infer(session_id, user_input, regenerate_id)) as events:
                async for event in events:
                    yield event
        finally:
            self.active_sessions.remove(session_id)

    async def _infer(
        self, session_id: str, user_input: str | None, regenerate_id: str | None
    ) -> AsyncIterator[dict]:
        session = self.get_session(session_id)
        if session.get("mode") == "group":
            if regenerate_id is not None:
                raise LocalError(GROUP_REGENERATE_UNAVAILABLE, 409)
            async with aclosing(self._infer_group(session, user_input)) as events:
                async for event in events:
                    yield event
            return
        turns = session["turns"]
        last = turns[-1] if turns else None
        if regenerate_id is not None:
            if last is None or last["id"] != regenerate_id:
                raise LocalError("Chỉ có thể tạo lại phản hồi của lượt cuối đang hiển thị.", 409)
            sources = last["sources"]
            history = last["history"]
            user_input = last["user_input"]
        else:
            sources = session["context"]
            history = [
                message for turn in turns for message in (
                    {"role": "user", "content": turn["user_input"]},
                    {"role": "assistant", "content": turn["response"]},
                )
            ]
        if not user_input or not user_input.strip():
            raise LocalError("Hãy nhập lời nói hoặc hành động của nhân vật.")
        try:
            config = self.config.load()
        except (OSError, ValueError):
            raise LocalError("Cấu hình inference cục bộ không hợp lệ.") from None
        if config is None:
            raise LocalError("Hãy lưu cấu hình inference trước khi gửi.")
        key = self.config.key(config.provider)
        if config.provider == "openrouter" and not key:
            raise LocalError("Cần đặt OPENROUTER_API_KEY phía server để dùng OpenRouter.")

        messages = last["request"]["messages"] if regenerate_id is not None else assemble(sources, history, user_input)
        self.check_secrets(messages)
        estimate = estimate_input(messages, config.bytes_per_token)
        budget = {
            "estimated_input": estimate,
            "bytes_per_token": config.bytes_per_token,
            "reserved": config.reserved_tokens,
            "output_reserved": config.max_output_tokens,
            "reasoning_reserved": config.reserved_reasoning_tokens,
            "window": config.context_window,
        }
        if estimate + config.reserved_tokens > config.context_window:
            raise LocalError(
                f"Vượt ngân sách context ước lượng: {estimate} token input "
                f"(hệ số {config.bytes_per_token} byte/token) + "
                f"{config.reserved_tokens} token dự phòng > cửa sổ {config.context_window}. "
                "Hãy mở phiên mới hoặc chọn context window phù hợp với server.", 422,
            )
        adapter = self.providers[config.provider]
        payload = adapter.payload(config, messages)
        self.check_secrets(payload)
        context_snapshot = {"sources": sources, "history": history, "user_input": user_input}
        yield {"type": "request", "payload": payload, "budget": budget, **context_snapshot}

        started = perf_counter()
        text = ""
        delivered = 0
        metadata = {}
        secrets = self.config.secrets()
        async with aclosing(adapter.events(config, payload, key)) as events:
            async for event in events:
                self.check_secrets(event)
                text += event.pop("text", "")
                if any(secret in text for secret in secrets):
                    raise InferenceError("Provider đã trả nội dung chứa thông tin xác thực.")
                lowered = text.lower()
                if any(marker in lowered for marker in INLINE_REASONING_MARKERS):
                    raise InferenceError("Provider gửi reasoning cùng lời thoại. Hãy cấu hình server để tách hai trường.")
                metadata.update(event)
                if config.streaming:
                    # Hold partial keys or reasoning delimiters split across chunks.
                    suffix = max(
                        (size for content, blocked in (
                            (text, secrets), (lowered, INLINE_REASONING_MARKERS),
                        ) for marker in blocked for size in range(1, len(marker))
                         if content.endswith(marker[:size])), default=0,
                    )
                    visible = len(text) - suffix
                    if visible > delivered:
                        yield {"type": "delta", "text": text[delivered:visible]}
                        delivered = visible
        if not text.strip():
            raise InferenceError("Provider không trả lời nhập vai có nội dung.")
        turn = {
            "id": str(uuid4()), "created_at": now(), "engine_version": __version__,
            **context_snapshot,
            "request": payload, "budget": budget, "provider": config.provider,
            "parameters": config.model_dump(exclude={"base_url", "max_batch_micro_turns"}),
            "model": metadata.get("model"), "usage": metadata.get("usage"),
            "latency_ms": round((perf_counter() - started) * 1000),
            "raw_response": {**metadata, "content": text}, "response": text,
        }
        self.check_secrets(turn)
        if not self.sessions.save_turn(
            session_id, turn, last["id"] if last else None, regenerate_id is not None,
        ):
            raise LocalError("Phiên đã thay đổi. Hãy mở lại trước khi gửi.", 409)
        yield {"type": "done", "turn": turn}

    async def _infer_group(self, session: dict, user_input: str | None) -> AsyncIterator[dict]:
        stage = "preflight"
        api_calls = 0
        try:
            if not user_input or not user_input.strip():
                raise LocalError("Hãy nhập lời nói hoặc hành động của nhân vật.")
            try:
                config = self.config.load()
            except (OSError, ValueError):
                raise LocalError("Cấu hình inference cục bộ không hợp lệ.") from None
            if config is None:
                raise LocalError("Hãy lưu cấu hình inference trước khi gửi.")
            key = self.config.key(config.provider)
            if config.provider == "openrouter" and not key:
                raise LocalError("Cần đặt OPENROUTER_API_KEY phía server để dùng OpenRouter.")

            context, messages = assemble_group(session, user_input, config.max_batch_micro_turns)
            self.check_secrets(context)
            estimate = estimate_input(messages, config.bytes_per_token)
            budget = {
                "estimated_input": estimate, "bytes_per_token": config.bytes_per_token,
                "reserved": config.reserved_tokens, "output_reserved": config.max_output_tokens,
                "reasoning_reserved": config.reserved_reasoning_tokens, "window": config.context_window,
            }
            if estimate + config.reserved_tokens > config.context_window:
                raise LocalError(
                    f"Vượt ngân sách context ước lượng: {estimate} token input + "
                    f"{config.reserved_tokens} token dự phòng > cửa sổ {config.context_window}.", 422,
                )
            adapter = self.providers[config.provider]
            payload = adapter.payload(config, messages)
            self.check_secrets(payload)
            yield {"type": "request", "payload": payload, "context": context, "budget": budget}

            stage = "provider"
            api_calls = 1
            yield {"type": "progress", "api_calls": api_calls}
            started = perf_counter()
            chunks = []
            metadata = {}
            usage = {}
            async with aclosing(adapter.events(config, payload, key, strict_completion=True)) as events:
                async for event in events:
                    chunks.append(event.pop("text", ""))
                    usage.update(event.pop("usage", {}))
                    metadata.update(event)
            latency_ms = round((perf_counter() - started) * 1000)
            if metadata.get("finish_reason") != "stop":
                raise InferenceError("Provider chưa xác nhận kết thúc batch bằng finish_reason=stop.")

            stage = "validation"
            raw_output = "".join(chunks)
            self.check_secrets(raw_output)
            allowed = {npc["speaker_id"] for npc in context["roster"]}
            micro_turns = parse_batch(raw_output, allowed, config.max_batch_micro_turns)
            if any(marker in text.lower() for marker in INLINE_REASONING_MARKERS
                   for text in (raw_output, *(turn["content"] for turn in micro_turns))):
                raise BatchOutputError("Provider gửi reasoning trong nội dung batch.")
            snapshot = {
                "id": str(uuid4()), "created_at": now(), "schema_version": 1, "engine_version": __version__,
                "context": context, "request": payload, "budget": budget, "provider": config.provider,
                "requested_model": config.model, "returned_model": metadata.get("model"),
                "finish_reason": metadata["finish_reason"],
                "parameters": config.model_dump(exclude={"base_url"}),
                "raw_visible_output": raw_output, "micro_turns": micro_turns, "usage": usage or None,
                "latency_ms": latency_ms, "api_calls": api_calls, "micro_turn_count": len(micro_turns),
            }
            self.check_secrets(snapshot)

            stage = "commit"
            round_ = self.sessions.append_group_batch(
                session["id"], user_input, snapshot, self.group_setup["scenario"],
            )
            summary = {field: snapshot[field] for field in (
                "id", "requested_model", "returned_model", "usage", "latency_ms", "api_calls", "micro_turn_count",
            )}
            yield {"type": "done", "round": round_, "generation": summary}
        except (BatchOutputError, InferenceError, LocalError, sqlite3.Error, OSError, UnicodeError) as error:
            if isinstance(error, (sqlite3.Error, OSError)):
                message = "Không thể lưu batch vào phiên. Lịch sử chưa được thay đổi."
            elif isinstance(error, UnicodeError):
                message = "Batch chứa Unicode không hợp lệ."
            else:
                message = str(error)
            yield {"type": "error", "stage": stage, "code": f"batch_{stage}_failed",
                   "message": message, "api_calls": api_calls}

    def approve(self, session_id: str, turn_id: str, comment: str) -> dict:
        if self.sessions.is_group(session_id):
            raise LocalError("L2.2 chưa hỗ trợ Golden Baseline cho phiên nhóm.", 409)
        session = self.get_session(session_id)
        turn = next((item for item in session["turns"] if item["id"] == turn_id), None)
        if turn is None:
            raise LocalError("Không tìm thấy lượt để phê duyệt.", 404)
        if not comment.strip():
            raise LocalError("Hãy ghi nhận xét trước khi phê duyệt.")
        snapshot = {
            **turn, "id": str(uuid4()), "turn_id": turn_id,
            "schema_version": 2 if "scenario" in turn["sources"] else 1,
            "session_id": session_id, "npc_id": session["npc_id"],
            "world_id": session["world_id"], "comment": comment, "approved_at": now(),
        }
        self.check_secrets(snapshot)
        self.baselines.create(snapshot)
        return snapshot
