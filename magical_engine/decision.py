import asyncio
import json
import os
from copy import deepcopy
from decimal import Decimal
from fractions import Fraction
from time import perf_counter
from typing import Annotated, Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from .context import ContextSelectionError, assemble_isolated
from .core import LocalError, Roleplay, now
from .storage import DecisionSnapshotStore


Identifier = Annotated[str, StringConstraints(min_length=1, max_length=80, pattern=r"^[a-zA-Z0-9_.-]+$")]
Label = Annotated[str, StringConstraints(min_length=1, max_length=300)]
Fixture = Literal["complete", "invalid_response", "timeout", "provider_error", "interrupted"]
ValueSource = Literal["model_probability", "model_assigned_score", "calibrated_probability", "ordinal"]
MAX_PAYLOAD_BYTES = 256 * 1024
TIMEOUT_SECONDS = 1
CHOICE_TOLERANCE = Fraction(1, 1_000_000)


class DecisionRequestError(LocalError):
    def __init__(self, message: str, status: int = 422, code: str = "invalid_request"):
        super().__init__(message, status)
        self.code = code


def check_decision_credential(value: dict) -> None:
    key = os.getenv("MAGICAL_ENGINE_DECISION_API_KEY")
    if key and json.dumps(key, ensure_ascii=False)[1:-1] in json.dumps(value, ensure_ascii=False):
        raise DecisionRequestError("Dữ liệu Decision chứa credential.")


class QuestionFields(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question_id: Identifier
    text: Annotated[str, StringConstraints(min_length=1, max_length=4000)]

    @model_validator(mode="after")
    def nonblank_question(self):
        if not self.text.strip():
            raise ValueError("Câu hỏi cần có nội dung.")
        return self


class NoulQuestion(QuestionFields):
    kind: Literal["noul"]
    zero_label: Label
    one_label: Label

    @model_validator(mode="after")
    def distinct_endpoints(self):
        zero, one = self.zero_label.strip(), self.one_label.strip()
        if not zero or not one or zero == one:
            raise ValueError("Hai đầu mút Noul cần có nội dung và khác nhau.")
        return self


class Option(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: Identifier
    label: Label

    @model_validator(mode="after")
    def nonblank_label(self):
        if not self.label.strip():
            raise ValueError("Mỗi mục cần có mô tả.")
        return self


Options = Annotated[list[Option], Field(min_length=2, max_length=32)]


def require_unique(options: list[Option]) -> None:
    if len({item.id for item in options}) != len(options):
        raise ValueError("ID lựa chọn hoặc mức không được trùng.")


class ChoiceQuestion(QuestionFields):
    kind: Literal["choice"]
    choices: Options

    @model_validator(mode="after")
    def unique_choices(self):
        require_unique(self.choices)
        return self


class ScoreQuestion(QuestionFields):
    kind: Literal["score"]
    levels: Options

    @model_validator(mode="after")
    def unique_levels(self):
        require_unique(self.levels)
        return self


class DecisionInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    npc_id: Identifier
    question: Annotated[NoulQuestion | ChoiceQuestion | ScoreQuestion, Field(discriminator="kind")]
    fixture: Fixture = "complete"


class OfflineProviderError(Exception):
    """The fixture simulates a provider failure, without a provider."""


class OfflineDecisionAdapter:
    async def evaluate(self, payload: dict, fixture: Fixture) -> str:
        if fixture == "timeout":
            raise TimeoutError
        if fixture == "provider_error":
            raise OfflineProviderError
        if fixture == "interrupted":
            return "{"
        if fixture == "invalid_response":
            return '{"value": 2}'

        question = payload["question"]
        if question["kind"] == "noul":
            result = {"value": 0.5}
        elif question["kind"] == "choice":
            result = {"distribution": [{"id": item["id"], "value": int(index == 0)}
                                       for index, item in enumerate(question["choices"])]}
        else:
            result = {"level_id": question["levels"][0]["id"]}
        return json.dumps(result, ensure_ascii=False)


def unique_json_keys(pairs: list[tuple]) -> dict:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate JSON field")
    return result


def unit_value(value: object) -> Fraction:
    if type(value) is int or (isinstance(value, Decimal) and value.is_finite()):
        if 0 <= value <= 1:
            return Fraction(value)
    raise ValueError("Expected a finite number in [0, 1]")


def validate_result(raw: str, question: dict) -> dict:
    if not isinstance(raw, str) or len(raw) > 32_768:
        raise ValueError("Invalid Decision response")
    result = json.loads(raw, object_pairs_hook=unique_json_keys, parse_float=Decimal, parse_constant=Decimal)
    validate_result_fields(result, question)
    return json.loads(raw)


def validate_result_fields(result: dict, question: dict) -> None:
    if not isinstance(result, dict):
        raise ValueError("Expected a Decision object")
    kind = question["kind"]
    if kind == "noul" and result.keys() == {"value"}:
        unit_value(result["value"])
    elif kind == "score" and result.keys() == {"level_id"}:
        if not any(result["level_id"] == level["id"] for level in question["levels"]):
            raise ValueError("Unknown level")
    elif kind == "choice" and result.keys() == {"distribution"}:
        allowed = {item["id"] for item in question["choices"]}
        distribution = result["distribution"]
        if not isinstance(distribution, list) or len(distribution) != len(allowed):
            raise ValueError("Choice must cover every option")
        total = Fraction()
        for item in distribution:
            if (not isinstance(item, dict) or item.keys() != {"id", "value"}
                    or not isinstance(item["id"], str) or item["id"] not in allowed):
                raise ValueError("Invalid or repeated choice ID")
            allowed.remove(item["id"])
            total += unit_value(item["value"])
        if abs(total - 1) > CHOICE_TOLERANCE:
            raise ValueError("Choice mass does not sum to 1 within tolerance")
    else:
        raise ValueError("Unexpected Decision result fields")


def decision_projection(session: dict, npc_id: str, round_id: str) -> tuple[dict, dict]:
    if session.get("mode") != "group":
        raise ContextSelectionError("Decision chỉ hỗ trợ phiên nhóm.")
    isolated, _ = assemble_isolated(session, npc_id, round_id)

    def dialogue(round_: dict) -> list[dict]:
        return [{"speaker_id": event["speaker_id"], "content": event["content"]}
                for event in round_["events"]]

    previous = isolated["history"]
    current = isolated["current_round"]
    projection = {
        "npc_id": npc_id, "sources": isolated["sources"], "public_roster": isolated["public_roster"],
        "history": [dialogue(item) for item in previous],
    }
    if current is not None:
        projection["current_round"] = dialogue(current)
    observed = [*previous, current] if current is not None else previous
    trace = {
        "session_id": session["id"], "round_id": round_id, "npc_id": npc_id,
        "last_observed_event_id": observed[-1]["events"][-1]["event_id"] if observed else None,
    }
    return projection, trace


class DecisionFoundation:
    def __init__(self, engine: Roleplay, snapshots: DecisionSnapshotStore):
        self.engine = engine
        self.snapshots = snapshots
        self.adapter = OfflineDecisionAdapter()

    def context(self, session_id: str, round_id: str, npc_id: str) -> tuple[dict, dict]:
        try:
            projection, trace = decision_projection(self.engine.get_session(session_id), npc_id, round_id)
            self.engine.check_secrets(projection)
            check_decision_credential(projection)
        except ContextSelectionError as error:
            raise DecisionRequestError(str(error), 404) from None
        except LocalError as error:
            raise DecisionRequestError(str(error), error.status) from None
        return projection, trace

    async def evaluate(self, session_id: str, round_id: str, request: DecisionInput) -> dict:
        projection, trace = self.context(session_id, round_id, request.npc_id)
        question = request.question.model_dump()
        payload = {"context": projection, "question": question}
        try:
            self.engine.check_secrets(question)
            check_decision_credential(question)
            size = len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        except UnicodeError:
            raise DecisionRequestError("Decision chứa Unicode không hợp lệ.") from None
        except LocalError as error:
            raise DecisionRequestError(str(error), error.status) from None
        if size > MAX_PAYLOAD_BYTES:
            raise DecisionRequestError("Decision vượt giới hạn kích thước context offline.", 413, "budget_exceeded")

        started = perf_counter()
        result, error = None, None
        try:
            async with asyncio.timeout(TIMEOUT_SECONDS):
                raw = await self.adapter.evaluate(deepcopy(payload), request.fixture)
        except TimeoutError:
            error = {"code": "timeout", "stage": "adapter"}
        except OfflineProviderError:
            error = {"code": "provider_error", "stage": "adapter"}
        latency = round((perf_counter() - started) * 1000, 3)
        if error is None:
            try:
                result = validate_result(raw, question)
            except (ValueError, ArithmeticError, RecursionError):
                error = {"code": "invalid_response", "stage": "validation"}
        source: ValueSource | None = None
        if result is not None:
            source = "ordinal" if question["kind"] == "score" else "model_assigned_score"
        snapshot = {
            "id": str(uuid4()), "schema_version": 1, "contract_version": 1, "projection_version": 1,
            "created_at": now(), "trace": trace, "projection": projection, "question": question,
            "result": result, "error": error, "value_source": source,
            "adapter": {"id": "offline-fixture", "offline": True, "fixture": request.fixture, "model": None},
            "adapter_calls": 1, "latency_ms": latency, "usage": None,
        }
        self.snapshots.create(snapshot)
        return snapshot

    def read(self, session_id: str, decision_id: UUID) -> dict:
        snapshot = self.snapshots.read(decision_id)
        if snapshot is None or snapshot["trace"]["session_id"] != session_id:
            raise LocalError("Không tìm thấy Decision Snapshot.", 404)
        return snapshot

    def list(self, session_id: str, round_id: str, npc_id: str) -> list[dict]:
        return self.snapshots.list_scope(session_id, round_id, npc_id)
