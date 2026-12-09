"""Local configuration, preview, reservations and snapshots for native Decisions."""

import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from time import monotonic, perf_counter
from typing import Annotated, Literal
from uuid import uuid4

import httpx
from pydantic import Field

from .core import now
from .decision import MAX_PAYLOAD_BYTES, ChoiceQuestion, DecisionFoundation, DecisionRequestError, Identifier
from .decision_journal import DecisionConfirmation, DecisionJournal
from .decision_profile import Count, DecisionProfileStore, StrictModel, digest, json_bytes, reject_secrets
from .live_decision import PREVIEW_SECONDS, QUESTIONS, DecisionDispatch
from .native_decision_adapter import ENDPOINT, MAPPING_VERSION, NativeDecisionAdapter, request_body


DISPOSITION = "proposal.speaker_disposition"
SCHEDULER_QUESTIONS = {
    "speak_now": QUESTIONS["speak_now"],
    "response_urgency": QUESTIONS["response_urgency"],
    DISPOSITION: ChoiceQuestion(
        question_id=DISPOSITION, kind="choice",
        text="Dựa trên những gì nhân vật biết và có thể làm trong cảnh hiện tại, nhân vật chọn lên tiếng bây giờ hay chủ động giữ im lặng?",
        choices=[{"id": "speak", "label": "Chọn lên tiếng lúc này"},
                 {"id": "withhold", "label": "Chủ động giữ im lặng trong lượt đánh giá này"}],
    ),
}


class NativeLimits(StrictModel):
    max_dispatches: Count
    total_questions: Count
    total_body_bytes: Count


class NativePolicy(NativeLimits):
    mode: Literal["managed", "hard_tokens"] = "managed"
    max_body_bytes: int = Field(strict=True, ge=1, le=MAX_PAYLOAD_BYTES)


class NativeGrantInput(NativeLimits):
    profile_revision: str
    expected_grant_id: str | None
    mode: Literal["managed", "hard_tokens"] = "managed"


class NativeProfileFields(StrictModel):
    enabled: bool = False
    model: str = Field(pattern=r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$", max_length=256)
    provider_slug: str = Field(pattern=r"^[a-z0-9][a-z0-9_/-]*$", max_length=100)
    returned_models: list[Annotated[str, Field(min_length=1, max_length=256)]] = Field(min_length=1, max_length=8)
    returned_provider: str = Field(min_length=1, max_length=100)
    route_approved: bool = Field(strict=True)
    data_collection: Literal["deny", "allow"] = "deny"
    timeout_ms: int = Field(default=30000, strict=True, ge=1, le=30000)
    budget_policy: NativePolicy


class NativeProfile(NativeProfileFields):
    schema_version: Literal[1] = 1
    revision: str


class NativeProfileEdit(NativeProfileFields):
    expected_revision: str | None


class NativeProfileStore(DecisionProfileStore):
    filename = "decision-native-inference.json"
    profile_type = NativeProfile


class CatalogEntry(StrictModel):
    question_id: Identifier
    question_version: int = Field(strict=True, ge=1, le=1)


class NativeSelection(StrictModel):
    npc_id: Identifier
    questions: list[CatalogEntry] = Field(min_length=1, max_length=3)

    def resolve(self, *, scheduler: bool = False) -> dict[str, dict]:
        catalog = SCHEDULER_QUESTIONS if scheduler else QUESTIONS
        resolved = {}
        for entry in self.questions:
            question = catalog.get(entry.question_id)
            if question is None or entry.question_id in resolved:
                raise DecisionRequestError("Danh mục câu hỏi không hợp lệ hoặc trùng ID.")
            resolved[entry.question_id] = question.model_dump()
        return resolved


@dataclass
class NativePreview:
    session: str
    round: str
    expires: float
    revision: str
    grant_id: str
    proof: dict


def native_key() -> str | None:
    return os.getenv("MAGICAL_ENGINE_DECISION_API_KEY") or None


class NativeDecisions(DecisionDispatch):
    snapshot_version = 3
    journal_name = "decision-native-dispatch"

    def __init__(self, directory: Path, foundation: DecisionFoundation, client: httpx.AsyncClient):
        super().__init__(directory, foundation)
        self.profiles = NativeProfileStore(directory)
        self.adapter = NativeDecisionAdapter(client)
        self.previews: dict[str, NativePreview] = {}

    def readiness(self, profile: NativeProfile | None, grant: dict | None) -> list[str]:
        if profile is None:
            return ["profile_missing"]
        issues = []
        if not profile.enabled:
            issues.append("profile_disabled")
        if not profile.route_approved:
            issues.append("route_not_approved")
        if not native_key():
            issues.append("credential_missing")
        if profile.budget_policy.mode != "managed":
            issues.append("hard_token_limit_unavailable")
        if self.journal.drifted(self.route_fingerprint(profile)):
            issues.append("runtime_drift")
        if not grant or grant["state"] != "active":
            issues.append("grant_unavailable" if not grant else "grant_" + grant["state"])
        return issues

    @staticmethod
    def route_fingerprint(profile: NativeProfile) -> str:
        return digest(json_bytes({"endpoint": ENDPOINT, "model": profile.model,
                                  "returned_models": sorted(set(profile.returned_models)),
                                  "provider_slug": profile.provider_slug, "returned_provider": profile.returned_provider,
                                  "data_collection": profile.data_collection, "approval_revision": profile.revision}))

    def configuration(self) -> dict:
        profile = self.profiles.load()
        grant = self.journal.grant(profile.revision if profile else None)
        issues = self.readiness(profile, grant)
        return {"profile": profile.model_dump() if profile else None, "grant": grant, "ready": not issues,
                "reasons": issues, "credential_present": bool(native_key()), "endpoint": ENDPOINT,
                "hard_token_limit": False, "concurrency": 1, "capability_evidence": "live_verification_required"}

    def save_profile(self, profile: NativeProfileEdit) -> dict:
        with self.journal.transaction():
            self.profiles.save(profile)
        return self.configuration()

    def issue_grant(self, approval: NativeGrantInput) -> dict:
        with self.journal.transaction() as db:
            profile = self.profiles.load()
            if not profile or profile.revision != approval.profile_revision:
                raise DecisionRequestError("Grant không khớp Native Decision profile.", 409, "profile_revision_conflict")
            if approval.mode != "managed" or profile.budget_policy.mode != "managed":
                raise DecisionRequestError("Native API chưa có hard token limit.", 409, "hard_token_limit_unavailable")
            if not profile.enabled or not profile.route_approved:
                raise DecisionRequestError("Native route chưa được duyệt.", 409, "route_not_approved")
            limits = approval.model_dump(include=set(NativeLimits.model_fields))
            if any(limit > getattr(profile.budget_policy, key) for key, limit in limits.items()):
                raise DecisionRequestError("Grant vượt policy Native Decision.", 422, "budget_exceeded")
            return self.journal.issue(db, profile.revision, limits, approval.expected_grant_id)

    def preview(self, session: str, round_id: str, selection: NativeSelection) -> dict:
        questions = selection.resolve()
        projection, trace = self.capture(session, round_id, selection.npc_id)
        profile = self.profiles.load()
        grant = self.journal.grant(profile.revision if profile else None)
        issues = self.readiness(profile, grant)
        proof = self.build_proof(selection, projection, trace, profile, questions)
        budget = proof["budget"]
        if profile and (budget["request_bytes"] > profile.budget_policy.max_body_bytes or
                        (grant and (budget["request_bytes"] > grant["remaining"]["total_body_bytes"] or
                                    budget["question_count"] > grant["remaining"]["total_questions"]))):
            issues.append("budget_exceeded")
        preview_id = None
        if not issues:
            current = monotonic()
            self.previews = {key: value for key, value in self.previews.items() if value.expires > current}
            if len(self.previews) >= 64:
                self.previews.pop(next(iter(self.previews)))
            preview_id = str(uuid4())
            self.previews[preview_id] = NativePreview(session, round_id, current + PREVIEW_SECONDS,
                                                      profile.revision, grant["id"], proof)
        return {**proof, "preview_id": preview_id, "ready": not issues, "reasons": issues, "grant": grant}

    def build_proof(
        self, selection: NativeSelection, projection: dict, trace: dict, profile: NativeProfile | None,
        questions: dict,
    ) -> dict:
        body = request_body(profile, projection, questions) if profile else None
        raw = json_bytes(body) if body else None
        if body:
            reject_secrets(body)
        byte_count = len(raw) if raw else None
        budget = {"policy": profile.budget_policy.model_dump() if profile else None,
                  "question_count": len(questions), "request_bytes": byte_count,
                  "estimated_request_tokens": (byte_count + 2) // 3 if byte_count else None,
                  "exact_prompt_tokens": None, "hard_token_limit": False,
                  "timeout_ms": profile.timeout_ms if profile else None, "concurrency": 1}
        return {"projection": projection, "projection_fingerprint": self.projection_hash(projection),
                 "trace": trace, "questions": selection.model_dump()["questions"], "catalog": questions,
                 "request": body, "request_hash": digest(raw) if raw else None, "budget": budget}

    def _stale(self, snapshot: dict) -> bool:
        trace = snapshot["trace"]
        try:
            projection, current = self.capture(trace["session_id"], trace["round_id"], trace["npc_id"])
            profile = self.profiles.load()
            catalog = NativeSelection(npc_id=trace["npc_id"], questions=snapshot["questions"]).resolve(
                scheduler="scheduler" in snapshot,
            )
        except DecisionRequestError:
            return True
        return (current != trace or self.projection_hash(projection) != snapshot["projection_fingerprint"]
                or profile is None or profile.revision != snapshot["profile_revision"] or catalog != snapshot["catalog"]
                or snapshot["mapping_version"] != MAPPING_VERSION)

    async def confirm(self, session: str, round_id: str, confirmation: DecisionConfirmation) -> dict:
        existing = self.existing(session, round_id, confirmation)
        if existing is not None:
            return existing
        with self.journal.worker() as owns_lock:
            if not owns_lock:
                existing = self.existing(session, round_id, confirmation)
                if existing is not None:
                    return existing
                raise DecisionRequestError("Một đánh giá Decision đang xử lý.", 409, "dispatch_busy")
            self.journal.reconcile(self.snapshots)
            existing = self.existing(session, round_id, confirmation)
            if existing is not None:
                return existing
            preview = self.previews.get(str(confirmation.preview_id))
            if preview and (preview.session, preview.round) != (session, round_id):
                raise DecisionRequestError("Không tìm thấy scope Decision.", 404, "scope_missing")
            if not preview or preview.expires <= monotonic():
                raise DecisionRequestError("Preview hết hạn hoặc không còn hiệu lực.", 409, "stale_preview")
            return await self.dispatch(preview, confirmation)

    async def dispatch(
        self, preview: NativePreview, confirmation: DecisionConfirmation, *,
        validate: Callable[[NativeProfile], None] | None = None,
    ) -> dict:
        """Reserve and dispatch an explicitly confirmed preview while holding the journal worker lock."""
        proof = preview.proof
        if preview.expires <= monotonic():
            raise DecisionRequestError("Preview hết hạn.", 409, "stale_preview")
        with self.journal.transaction() as db:
            profile = self.profiles.load()
            if not profile or profile.revision != preview.revision:
                raise DecisionRequestError("Native profile đã thay đổi.", 409, "stale_preview")
            snapshot = {**proof, "id": str(uuid4()), "created_at": now(), "schema_version": 3,
                        "mode": "native", "contract_version": 1, "projection_version": 1,
                        "mapping_version": MAPPING_VERSION, "profile_revision": profile.revision,
                        "runtime_fingerprint": self.route_fingerprint(profile),
                        "confirmation_id": str(confirmation.confirmation_id), "preview_id": str(confirmation.preview_id),
                        "grant_id": preview.grant_id, "adapter": {"id": "openrouter-decisions", "model": profile.model},
                        "approved_route": {"endpoint": ENDPOINT, "provider_slug": profile.provider_slug,
                                           "returned_provider": profile.returned_provider,
                                           "returned_models": profile.returned_models,
                                           "data_collection": profile.data_collection},
                        "dispatch_state": "reserved", "adapter_calls": None, "answers": {}, "error": None,
                        "latency_ms": None, "provider_identity": None, "usage": None, "http_status": None}
            wire = json_bytes(request_body(profile, proof["projection"], proof["catalog"]))
            if (self._stale(snapshot) or digest(wire) != proof["request_hash"]
                    or wire != json_bytes(proof["request"]) or len(wire) != proof["budget"]["request_bytes"]
                    or len(wire) > profile.budget_policy.max_body_bytes):
                raise DecisionRequestError("Context hoặc catalog Decision đã thay đổi.", 409, "stale_preview")
            grant = self.journal.active(db, profile.revision)
            key = native_key()
            if (not key or not profile.enabled or not profile.route_approved or profile.budget_policy.mode != "managed"
                    or DecisionJournal.has_drift(db, snapshot["runtime_fingerprint"])):
                raise DecisionRequestError("Native route không còn sẵn sàng.", 409, "capability_unverified")
            if not grant or grant["id"] != preview.grant_id:
                raise DecisionRequestError("Grant của preview đã thay đổi.", 409, "grant_unavailable")
            snapshot["reservation"] = {"dispatches": 1, "questions": proof["budget"]["question_count"],
                                       "body_bytes": proof["budget"]["request_bytes"]}
            reject_secrets(snapshot)
            if validate is not None:
                validate(profile)
            self.journal.reserve(db, confirmation, grant["id"], snapshot)
        self.previews.pop(str(confirmation.preview_id), None)
        started = perf_counter()
        outcome = await self.adapter.evaluate(profile, proof["request"], proof["catalog"], key)
        uncertain = ((outcome["error"] or {}).get("code") in {"timeout", "transport_error"}
                     or outcome["http_status"] is None)
        snapshot.update(outcome, adapter_calls=1, dispatch_state="outcome_unknown" if uncertain else "completed",
                        latency_ms=round((perf_counter() - started) * 1000, 3))
        self.snapshots.create(snapshot)
        receipt = None
        if "scheduler" in snapshot:
            receipt = (digest(json_bytes(snapshot)), snapshot["dispatch_state"])
        self.journal.finish(snapshot["id"], (snapshot["error"] or {}).get("code") == "runtime_drift", receipt=receipt)
        return {**snapshot, "stale": self._stale(snapshot)}
