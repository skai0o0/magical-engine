"""One explicitly confirmed Scheduler cycle over an L2 trigger Event."""

import json
from collections.abc import Callable
from contextlib import aclosing, closing
from dataclasses import dataclass
from datetime import UTC, datetime
from secrets import randbits
from time import monotonic
from typing import Annotated
from uuid import UUID, uuid4, uuid5

from pydantic import AwareDatetime, Field

from .config import ProviderConfig
from .context import ContextSelectionError, assemble_isolated, estimate_input
from .core import LocalError
from .decision import DecisionRequestError, unique_json_keys, validate_result
from .decision_journal import DecisionConfirmation
from .decision_profile import Count, Digest, StrictModel, digest, json_bytes, reject_secrets
from .live_decision import PREVIEW_SECONDS
from .native_decision import (
    DISPOSITION, SCHEDULER_QUESTIONS, NativeDecisions, NativeLimits, NativePreview, NativeProfile, NativeSelection,
)
from .native_decision_adapter import ENDPOINT, MAPPING_VERSION

REQUIRED = tuple(SCHEDULER_QUESTIONS)
CATALOG = {key: question.model_dump() for key, question in SCHEDULER_QUESTIONS.items()}
CATALOG_VERSION = 1
TIE_ALGORITHM = "sha256-seeded-draw-v1"
URGENCY = {"low": 0, "medium": 1, "high": 2}


def fingerprint(value: dict) -> str:
    return digest(json_bytes(value))


class ApprovedRoute(StrictModel):
    provider: str
    endpoint: str
    model: str


class RoleplayLimits(StrictModel):
    max_dispatches: Annotated[int, Field(strict=True, ge=0, le=1)]
    max_output_tokens: Count
    timeout_seconds: Annotated[float, Field(gt=0, le=900)]


class LivePermit(StrictModel):
    id: UUID
    synthetic_session_id: UUID
    round_id: UUID
    trigger_event_id: UUID
    pin_sha256: Digest
    native_grant_id: UUID
    native_route: ApprovedRoute
    roleplay_route: ApprovedRoute
    expires_at: AwareDatetime
    native_limits: NativeLimits
    roleplay_limits: RoleplayLimits
    revoked: Annotated[bool, Field(strict=True)] = False

    @property
    def scope(self) -> tuple[str, str, str]:
        return str(self.synthetic_session_id), str(self.round_id), str(self.trigger_event_id)

    @property
    def sha256(self) -> str:
        return fingerprint(self.model_dump(mode="json"))


def arbitrate(eligible: list[str], answers: dict, seed: str) -> dict:
    result = {"status": "PAUSED", "speaker_id": None, "finalists": [], "tie_draws": {},
              "tie_algorithm": TIE_ALGORITHM, "seed": seed}
    if set(answers) != set(eligible) or any(set(values) != set(REQUIRED) for values in answers.values()):
        return result
    if not eligible:
        return {**result, "status": "NO_ELIGIBLE_NPC"}
    speakers = {npc: URGENCY[answers[npc]["response_urgency"]["urgency"]]
                for npc in eligible if answers[npc][DISPOSITION]["selection"] == "speak"}
    if not speakers:
        return {**result, "status": "VOLUNTARY_SILENCE"}
    finalists = sorted(npc for npc, rank in speakers.items() if rank == max(speakers.values()))
    draws = {npc: fingerprint({"algorithm": TIE_ALGORITHM, "seed": seed, "npc_id": npc})
             for npc in finalists} if len(finalists) > 1 else {}
    speaker = min(finalists, key=lambda npc: (draws.get(npc, ""), npc))
    return {**result, "status": "SPEAKER_SELECTED", "speaker_id": speaker, "finalists": finalists, "tie_draws": draws}


@dataclass
class Wave:
    scope: tuple[str, str, str]
    record: dict
    previous_id: str | None
    expires: float
    grant_id: str | None
    requests: dict[str, NativePreview]
    budget: dict
    permit: LivePermit | None


class Scheduler:
    def __init__(self, native: NativeDecisions, *, mock_transport: bool):
        self.native = native
        self.engine = native.foundation.engine
        self.mock_transport = mock_transport
        self.permit_path = native.journal.path.with_name("scheduler-live-permit.json")
        self.previews: dict[str, Wave] = {}
        with closing(native.journal.connect()) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS scheduler_cycle (
                    id TEXT PRIMARY KEY, session_id TEXT NOT NULL, round_id TEXT NOT NULL,
                    event_id TEXT NOT NULL, record BLOB NOT NULL
                );
                CREATE INDEX IF NOT EXISTS scheduler_scope ON scheduler_cycle(session_id, round_id, event_id);
                CREATE TABLE IF NOT EXISTS scheduler_confirmation (
                    id TEXT PRIMARY KEY, preview_id TEXT NOT NULL UNIQUE,
                    cycle_id TEXT NOT NULL REFERENCES scheduler_cycle(id)
                );
                CREATE TABLE IF NOT EXISTS scheduler_live_claim (
                    permit_id TEXT PRIMARY KEY, permit_sha256 TEXT NOT NULL,
                    event_id TEXT NOT NULL UNIQUE, cycle_id TEXT NOT NULL UNIQUE REFERENCES scheduler_cycle(id),
                    roleplay_reservation BLOB
                );
            """)

    def read_live_permit(self) -> LivePermit | None:
        try:
            return LivePermit.model_validate(json.loads(self.permit_path.read_bytes(), object_pairs_hook=unique_json_keys))
        except FileNotFoundError:
            return None
        except (OSError, ValueError):
            raise DecisionRequestError("Scheduler live permit không hợp lệ.", 409, "live_permit_invalid") from None

    @staticmethod
    def validate_permit(permit: LivePermit, scope: tuple[str, str, str], pin: dict, grant_id: str | None) -> None:
        if permit.revoked:
            raise DecisionRequestError("Scheduler live permit đã bị thu hồi.", 409, "live_permit_revoked")
        if permit.expires_at <= datetime.now(UTC):
            raise DecisionRequestError("Scheduler live permit đã hết hạn.", 409, "live_permit_expired")
        roleplay = pin["roleplay_profile"]
        route = {"provider": roleplay["provider"], "endpoint": pin["roleplay_endpoint"],
                 "model": roleplay["model"]} if roleplay else None
        if (permit.scope != scope or permit.pin_sha256 != fingerprint(pin) or str(permit.native_grant_id) != grant_id
                or permit.native_route.model_dump() != pin["native_route"] or permit.roleplay_route.model_dump() != route):
            raise DecisionRequestError("Scheduler live permit không khớp.", 409, "live_permit_mismatch")

    def require_live_permit(
        self, expected: LivePermit, scope: tuple[str, str, str], pin: dict, grant_id: str | None,
    ) -> None:
        permit = self.read_live_permit()
        if permit is None:
            raise DecisionRequestError("Thiếu Scheduler live permit.", 409, "live_permit_missing")
        self.validate_permit(permit, scope, pin, grant_id)
        if permit.sha256 != expected.sha256:
            raise DecisionRequestError("Scheduler live permit đã thay đổi.", 409, "live_permit_mismatch")

    def roleplay_profile(self, state: dict, round_id: str, eligible: list[str]) -> ProviderConfig | None:
        try:
            config = self.engine.config.load()
            if config is not None:
                reject_secrets(config.model_dump())
        except DecisionRequestError:
            if eligible:
                raise
            return None
        except (OSError, ValueError):
            if eligible:
                raise DecisionRequestError("Roleplay profile không hợp lệ.", 409, "roleplay_profile_invalid") from None
            return None
        if not eligible:
            return config
        if config is None:
            raise DecisionRequestError("Thiếu Roleplay profile.", 409, "roleplay_profile_missing")
        if config.provider not in self.engine.providers:
            raise DecisionRequestError("Roleplay route không sẵn sàng.", 409, "roleplay_route_unavailable")
        if config.provider == "openrouter" and not self.engine.config.key(config.provider):
            raise DecisionRequestError("Thiếu Roleplay credential.", 409, "roleplay_credential_missing")
        try:
            for npc in eligible:
                context, messages = assemble_isolated(state, npc, round_id)
                self.engine.check_secrets(context)
                if estimate_input(messages, config.bytes_per_token) + config.reserved_tokens > config.context_window:
                    raise DecisionRequestError("Vượt ngân sách context Roleplay.", 409, "roleplay_context_exceeded")
        except ContextSelectionError:
            raise DecisionRequestError("Không thể tạo context Roleplay.", 409, "roleplay_context_unavailable") from None
        return config

    def capture(self, scope: tuple[str, str, str], state: dict | None = None) -> tuple[dict, dict]:
        session, round_id, event_id = scope
        if state is None:
            state = self.engine.get_session(session)
        if state.get("mode") != "group":
            raise DecisionRequestError("Scheduler cần phiên nhóm.", 404, "scope_missing")
        round_ = self.engine.sequential_round(state, round_id)
        if state["context_mode"] != "isolated" or state["rounds"][-1]["id"] != round_id:
            raise DecisionRequestError("Scheduler cần Round hiện tại với Context Isolation.", 409, "round_unavailable")
        event = next((event for event in round_["events"] if event["id"] == event_id), None)
        if event is None:
            raise DecisionRequestError("Không tìm thấy Event kích hoạt.", 404, "scope_missing")
        members = [member["character_id"] for member in state["participants"]]
        observers = event.get("observer_ids")
        if (len(set(members)) != len(members) or "player" not in members or not isinstance(observers, list)
                or len(set(observers)) != len(observers) or event["speaker_id"] not in observers):
            raise DecisionRequestError("Không xác định được NPC quan sát Event.", 409, "roster_unknown")
        eligible = sorted((set(members) & set(observers)) - {"player"})
        roleplay = self.roleplay_profile(state, round_id, eligible)
        projections = {npc: self.native.capture_state(state, round_id, npc) for npc in eligible}
        profile = self.native.profiles.load()
        # Roleplay increments api_calls before inference. Content, visibility and the event head
        # are the authoritative state for this decision and do not include dispatch telemetry.
        rounds = [{key: item[key] for key in ("id", "generation_mode", "state", "events")}
                  for item in state["rounds"]]
        pin = {"session_id": session, "round_id": round_id, "trigger_event_id": event_id,
               "head_event_id": round_["events"][-1]["id"], "eligible_npcs": eligible,
               "trigger_observers": sorted(set(observers) & set(members)),
               "context_revision": fingerprint({"world_id": state["world_id"], "context": state["context"],
                                                "participants": state["participants"], "rounds": rounds}),
               "catalog_version": CATALOG_VERSION, "catalog_sha256": fingerprint(CATALOG),
               "mapping_version": MAPPING_VERSION, "profile_revision": profile.revision if profile else None,
               "route_fingerprint": self.native.route_fingerprint(profile) if profile else None,
               "native_profile_sha256": fingerprint(profile.model_dump()) if profile else None,
               "native_route": {"provider": profile.provider_slug, "endpoint": ENDPOINT, "model": profile.model}
               if profile else None,
               "roleplay_profile": roleplay.model_dump() if roleplay else None,
               "roleplay_endpoint": roleplay.endpoint if roleplay else None,
               "projections": {npc: self.native.projection_hash(data[0]) for npc, data in projections.items()}}
        return pin, projections

    def latest(self, scope: tuple[str, str, str], *, cycle_id: str | None = None) -> dict | None:
        with closing(self.native.journal.connect()) as db:
            row = db.execute("""
                SELECT cycle.record, claim.roleplay_reservation FROM scheduler_cycle AS cycle
                LEFT JOIN scheduler_live_claim AS claim ON claim.cycle_id=cycle.id
                WHERE cycle.session_id=? AND cycle.round_id=? AND cycle.event_id=?
                AND (? IS NULL OR cycle.id=?) ORDER BY cycle.rowid DESC LIMIT 1
            """, (*scope, cycle_id, cycle_id)).fetchone()
        if not row:
            return None
        record = json.loads(row["record"])
        if row["roleplay_reservation"] is not None:
            record["roleplay_reservation"] = json.loads(row["roleplay_reservation"])
        return record

    def inspect(self, scope: tuple[str, str, str]) -> dict:
        record = self.latest(scope)
        if record and record["status"] == "PAUSED":
            record, _, unknown = self.assess(record)
            if unknown:
                record["reason"] = "dispatch_outcome_unknown"
            elif record["execution"] != "started" and record.get("execution_mode") != "live_authorized":
                try:
                    self.ensure_authoritative(scope, record["pin"])
                except DecisionRequestError:
                    record["reason"] = "stale_pin"
        if record and record.get("execution_mode") == "live_authorized":
            return {"available": True, "outcome": record, "execution_mode": "live_authorized"}
        try:
            permit = self.read_live_permit()
        except DecisionRequestError as error:
            return {"available": False, "outcome": record, "reason": error.code}
        if permit is None and not self.mock_transport:
            return {"available": False, "outcome": record}
        mode = "live_authorized" if permit else "mock"
        if permit:
            try:
                pin, _ = self.capture(scope)
                grant = self.native.journal.grant(pin["profile_revision"])
                self.validate_permit(permit, scope, pin, grant["id"] if grant else None)
            except LocalError as error:
                return {"available": False, "outcome": record, "reason": getattr(error, "code", "round_unavailable")}
        return {"available": True, "outcome": record, "execution_mode": mode}

    def attempts(self, cycle_id: str) -> list:
        with closing(self.native.journal.connect()) as db:
            return db.execute("""
                SELECT a.*, r.snapshot_sha256, r.dispatch_state, c.preview_id AS scheduler_preview_id
                FROM decision_attempt AS a
                LEFT JOIN decision_receipt AS r ON r.attempt_id = a.id
                LEFT JOIN scheduler_confirmation AS c
                    ON c.cycle_id = ? AND c.id = json_extract(a.pending_snapshot, '$.scheduler.authorization_id')
                WHERE json_extract(a.pending_snapshot, '$.scheduler.transaction_id')=?
                ORDER BY a.rowid
            """, (cycle_id, cycle_id)).fetchall()

    @staticmethod
    def valid_answer(name: str, answer: dict) -> dict:
        if answer["error"] is not None:
            raise ValueError("Unsuccessful answer")
        validate_result(json_bytes(answer["result"]).decode(), CATALOG[name])
        expected_source = "ordinal" if name == "response_urgency" else "model_probability"
        if answer["value_source"] != expected_source:
            raise ValueError("Unexpected value source")
        if name == DISPOSITION:
            choice = answer["native_evidence"]["choice"]
            if choice not in ("speak", "withhold"):
                raise ValueError("Invalid choice")
            return {"selection": choice}
        if name == "response_urgency":
            return {"urgency": answer["result"]["level_id"]}
        return {}

    def assess(self, record: dict) -> tuple[dict, dict[str, list[str]], bool]:
        pin = record["pin"]
        eligible = pin["eligible_npcs"]
        answers = {npc: {} for npc in eligible}
        questions = {npc: dict.fromkeys(REQUIRED, "missing") for npc in eligible}
        receipts = []
        unknown = False
        for row in self.attempts(record["id"]):
            pending = json.loads(row["pending_snapshot"])
            binding = pending["scheduler"]
            npc = pending["trace"]["npc_id"]
            names = [question["question_id"] for question in pending["questions"]]
            receipt = {"npc_id": npc, "snapshot_id": row["id"], "reservation_id": row["id"],
                       "preview_id": row["preview_id"], "confirmation_id": row["confirmation_id"],
                       "authorization_id": binding["authorization_id"],
                       "scheduler_preview_id": binding["preview_id"], "grant_id": row["grant_id"],
                       "request_sha256": pending["request_hash"], "snapshot_sha256": row["snapshot_sha256"],
                       "projection_sha256": pending["projection_fingerprint"], "questions": pending["questions"],
                       "reservation": pending["reservation"], "dispatch_state": row["dispatch_state"] or "unsealed"}
            receipts.append(receipt)
            is_unknown = not row["finished"] or row["dispatch_state"] != "completed"
            unknown |= is_unknown
            if (npc not in answers or not names or not set(names) <= set(REQUIRED)
                    or not row["scheduler_preview_id"] or binding["preview_id"] != row["scheduler_preview_id"]
                    or binding["pin_sha256"] != fingerprint(pin)
                    or binding.get("live_permit_id") != record.get("live_permit_id")
                    or pending["trace"]["session_id"] != pin["session_id"]
                    or pending["trace"]["round_id"] != pin["round_id"]
                    or pending["projection_fingerprint"] != pin["projections"][npc]):
                return {**record, "attempts": receipts, "question_statuses": questions}, {}, True
            snapshot = None
            if not is_unknown:
                try:
                    loaded = self.native.snapshots.read(UUID(row["id"]))
                    pinned_fields = ("id", "trace", "projection_fingerprint", "scheduler", "questions", "catalog",
                                     "mapping_version", "profile_revision", "runtime_fingerprint", "request_hash",
                                     "preview_id", "confirmation_id", "grant_id", "reservation")
                    if (loaded and fingerprint(loaded) == row["snapshot_sha256"]
                            and all(loaded[key] == pending[key] for key in pinned_fields)):
                        snapshot = loaded
                except (KeyError, ValueError, TypeError, OSError):
                    pass
            for name in names:
                answers[npc].pop(name, None)
                if is_unknown or snapshot is None:
                    questions[npc][name] = "outcome_unknown" if is_unknown else "invalidated"
                    continue
                try:
                    value = self.valid_answer(name, snapshot["answers"][name])
                except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
                    question_error = snapshot["answers"].get(name, {}).get("error")
                    questions[npc][name] = question_error or "invalid_answer"
                    continue
                questions[npc][name] = "valid"
                answers[npc][name] = {**value, "snapshot_id": row["id"], "snapshot_sha256": row["snapshot_sha256"]}
        missing = {npc: [name for name in REQUIRED if name not in values] for npc, values in answers.items()}
        result = {**record, "attempts": receipts, "question_statuses": questions, "answers": answers,
                  "native_reservations": len(receipts)}
        return result, {npc: names for npc, names in missing.items() if names}, unknown

    def ensure_authoritative(self, scope: tuple[str, str, str], pin: dict, state: dict | None = None) -> None:
        try:
            current, _ = self.capture(scope, self.engine.normalize_group(state) if state is not None else None)
        except LocalError:
            current = None
        if current != pin:
            raise DecisionRequestError("Scheduler pin đã thay đổi. Hãy xem trước lại.", 409, "stale_pin")

    def build_wave(self, scope: tuple[str, str, str]) -> tuple[Wave | None, dict]:
        current = self.latest(scope)
        live_claimed = current is not None and current.get("execution_mode") == "live_authorized"
        try:
            permit = self.read_live_permit()
            if permit is None and not self.mock_transport and not live_claimed:
                return None, {"status": "PAUSED", "reasons": ["mock_transport_required"]}
        except LocalError as error:
            return None, {"status": "PAUSED", "reasons": [getattr(error, "code", "round_unavailable")]}
        mode = "live_authorized" if permit else "mock"
        if current:
            current, missing, unknown = self.assess(current)
            reason = None
            if unknown:
                reason = "dispatch_outcome_unknown"
            elif current["execution"] in ("started", "failed"):
                reason = "execution_closed"
            elif current["status"] != "PAUSED":
                reason = "cycle_complete"
            elif live_claimed:
                reason = "live_cycle_closed"
            if reason:
                return None, {"status": current["status"], "reasons": [reason],
                              "execution_mode": current.get("execution_mode", "mock")}
        try:
            pin, projections = self.capture(scope)
        except LocalError as error:
            return None, {"status": "PAUSED", "reasons": [getattr(error, "code", "round_unavailable")]}
        if current and current["pin"] == pin and not permit:
            record = current
        else:
            record = {"id": str(uuid4()), "seed": str(randbits(128)), "pin": pin,
                      "status": "PAUSED", "reason": "assessment_in_progress", "execution": None,
                      "speaker_id": None, "native_reservations": 0, "roleplay_dispatches": 0}
            missing = {npc: list(REQUIRED) for npc in pin["eligible_npcs"]}
        record["execution_mode"] = mode
        profile = self.native.profiles.load()
        grant = self.native.journal.grant(pin["profile_revision"]) if pin["eligible_npcs"] or permit else None
        grant_id = grant["id"] if grant else None
        if permit:
            try:
                self.validate_permit(permit, scope, pin, grant_id)
                with closing(self.native.journal.connect()) as db:
                    used = db.execute("SELECT 1 FROM scheduler_live_claim WHERE permit_id=? OR event_id=?",
                                      (str(permit.id), scope[2])).fetchone()
                if used:
                    raise DecisionRequestError("Scheduler live permit đã dùng.", 409, "live_permit_used")
                self.validate_roleplay_limits(permit, pin)
            except DecisionRequestError as error:
                return None, {"status": "PAUSED", "reasons": [error.code], "execution_mode": mode}
            record["live_permit_id"] = str(permit.id)
        issues = self.native.readiness(profile, grant) if pin["eligible_npcs"] else []
        if not missing and "grant_exhausted" in issues:
            issues.remove("grant_exhausted")
        expires = monotonic() + PREVIEW_SECONDS
        requests = {}
        for npc, names in missing.items():
            selection = NativeSelection(npc_id=npc, questions=[
                {"question_id": name, "question_version": 1} for name in names
            ])
            proof = self.native.build_proof(selection, *projections[npc], profile, selection.resolve(scheduler=True))
            requests[npc] = NativePreview(scope[0], scope[1], expires, pin["profile_revision"],
                                          grant_id, proof)
        budget = {"max_dispatches": len(requests), "total_questions": sum(map(len, missing.values())),
                  "total_body_bytes": sum(item.proof["budget"]["request_bytes"] or 0 for item in requests.values())}
        if requests and (profile and any(
            item.proof["budget"]["request_bytes"] > profile.budget_policy.max_body_bytes for item in requests.values()
        ) or grant and any(total > grant["remaining"][name] for name, total in budget.items())):
            issues.append("budget_exceeded")
        if permit and any(total > getattr(permit.native_limits, name) for name, total in budget.items()):
            issues.append("live_native_budget_exceeded")
        proof = {"status": "PAUSED", "reasons": issues, "pin": pin, "budget": budget,
                 "grant_id": grant_id, "questions_by_npc": missing, "execution_mode": mode,
                 "request_sha256_by_npc": {npc: item.proof["request_hash"] for npc, item in requests.items()}}
        if permit:
            proof.update(live_permit_id=str(permit.id), roleplay_limits=permit.roleplay_limits.model_dump())
        if issues:
            return None, proof
        return Wave(scope, record, current["id"] if current else None, expires, grant_id, requests, budget, permit), proof

    def validate_roleplay_limits(self, permit: LivePermit, pin: dict) -> None:
        if not pin["eligible_npcs"]:
            return
        profile = pin["roleplay_profile"]
        limits = permit.roleplay_limits
        if (limits.max_dispatches != 1 or not profile["output_includes_reasoning"]
                or profile["max_output_tokens"] > limits.max_output_tokens
                or profile["timeout_seconds"] > limits.timeout_seconds):
            raise DecisionRequestError("Vượt ngân sách Roleplay.", 409, "live_roleplay_budget_exceeded")
        if not self.engine.config.key(profile["provider"]):
            raise DecisionRequestError("Thiếu Roleplay credential.", 409, "roleplay_credential_missing")

    def preview(self, scope: tuple[str, str, str]) -> dict:
        wave, proof = self.build_wave(scope)
        preview_id = None
        if wave:
            preview_id = str(uuid4())
            self.previews = {key: item for key, item in self.previews.items() if item.expires > monotonic()}
            if len(self.previews) >= 16:
                self.previews.pop(next(iter(self.previews)))
            self.previews[preview_id] = wave
        return {**proof, "preview_id": preview_id}

    def existing(self, scope: tuple[str, str, str], authorization: DecisionConfirmation) -> dict | None:
        with closing(self.native.journal.connect()) as db:
            rows = db.execute("""
                SELECT * FROM scheduler_confirmation WHERE id=? OR preview_id=?
            """, (str(authorization.confirmation_id), str(authorization.preview_id))).fetchall()
        if not rows:
            return None
        row = rows[0]
        record = self.latest(scope, cycle_id=row["cycle_id"])
        if not record:
            raise DecisionRequestError("Không tìm thấy Scheduler scope.", 404, "scope_missing")
        if len(rows) != 1 or row["id"] != str(authorization.confirmation_id) or row["preview_id"] != str(authorization.preview_id):
            raise DecisionRequestError("Xác nhận Scheduler đã dùng.", 409, "confirmation_conflict")
        return record

    def store(
        self, scope: tuple[str, str, str], record: dict, authorization: DecisionConfirmation | None = None,
        *, permit: LivePermit | None = None, grant_id: str | None = None,
    ) -> None:
        with self.native.journal.transaction() as db:
            db.execute("""
                INSERT INTO scheduler_cycle VALUES (?,?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET record=excluded.record
            """, (record["id"], *scope, json_bytes(record)))
            if authorization:
                db.execute("INSERT INTO scheduler_confirmation VALUES (?,?,?)",
                           (str(authorization.confirmation_id), str(authorization.preview_id), record["id"]))
            if permit:
                self.require_live_permit(permit, scope, record["pin"], grant_id)
                claim = db.execute("""
                    INSERT INTO scheduler_live_claim (permit_id, permit_sha256, event_id, cycle_id) VALUES (?,?,?,?)
                    ON CONFLICT DO NOTHING
                """, (str(permit.id), permit.sha256, scope[2], record["id"]))
                if claim.rowcount != 1:
                    raise DecisionRequestError("Scheduler live permit đã dùng.", 409, "live_permit_used")

    async def confirm(self, scope: tuple[str, str, str], authorization: DecisionConfirmation) -> dict:
        existing = self.existing(scope, authorization)
        if existing is not None:
            return existing
        with self.native.journal.worker() as owns_lock:
            if not owns_lock:
                return {"status": "PAUSED", "reason": "dispatch_busy"}
            self.native.journal.reconcile(self.native.snapshots)
            existing = self.existing(scope, authorization)
            if existing is not None:
                return existing
            preview_id = str(authorization.preview_id)
            wave = self.previews.get(preview_id)
            if wave is None or wave.scope != scope or wave.expires <= monotonic():
                try:
                    enabled = self.mock_transport or self.read_live_permit() is not None
                except DecisionRequestError as error:
                    return {"status": "PAUSED", "reason": error.code}
                return {"status": "PAUSED", "reason": "stale_preview" if enabled else "mock_transport_required"}
            self.previews.pop(preview_id)
            record = wave.record
            pin = record["pin"]
            permit = wave.permit

            def validate(state: dict | None = None) -> None:
                self.ensure_authoritative(scope, pin, state)
                if permit:
                    self.require_live_permit(permit, scope, pin, wave.grant_id)
                    self.validate_roleplay_limits(permit, pin)

            def validate_native(profile: NativeProfile) -> None:
                if fingerprint(profile.model_dump()) != pin["native_profile_sha256"]:
                    raise DecisionRequestError("Native profile đã thay đổi.", 409, "stale_pin")
                validate()

            try:
                if permit:
                    validate()
                current, proof = self.build_wave(scope)
                if (current is None or current.record["pin"] != pin or current.previous_id != wave.previous_id
                    or current.grant_id != wave.grant_id or current.budget != wave.budget
                    or current.permit != permit
                    or proof["request_sha256_by_npc"] != {npc: item.proof["request_hash"] for npc, item in wave.requests.items()}
                    or current.record.get("attempts") != record.get("attempts")):
                    return {"status": "PAUSED", "reason": (proof["reasons"] or ["stale_preview"])[0]}
                reason = "live_cycle_interrupted" if permit else "assessment_in_progress"
                self.store(scope, {**record, "reason": reason, "status": "PAUSED"}, authorization,
                           permit=permit, grant_id=wave.grant_id)
            except DecisionRequestError as error:
                return {"status": "PAUSED", "reason": error.code}
            record = {**record, "reason": "assessment_in_progress", "status": "PAUSED"}
            for npc, preview in wave.requests.items():
                preview.proof["scheduler"] = {
                    "transaction_id": record["id"], "pin_sha256": fingerprint(pin),
                    "authorization_id": str(authorization.confirmation_id), "preview_id": preview_id,
                }
                if permit:
                    preview.proof["scheduler"]["live_permit_id"] = str(permit.id)
                confirmation = DecisionConfirmation(
                    preview_id=uuid5(authorization.preview_id, npc),
                    confirmation_id=uuid5(authorization.confirmation_id, npc),
                )
                try:
                    snapshot = await self.native.dispatch(preview, confirmation, validate=validate_native)
                except DecisionRequestError as error:
                    record["reason"] = error.code
                    break
                if snapshot["dispatch_state"] == "outcome_unknown":
                    record["reason"] = "dispatch_outcome_unknown"
                    break
                if snapshot["error"] or any(answer["error"] for answer in snapshot["answers"].values()):
                    record["reason"] = "mandatory_results_incomplete"
                    break
            record, missing, unknown = self.assess(record)
            if record["reason"] == "assessment_in_progress":
                if missing or unknown:
                    record["reason"] = "dispatch_outcome_unknown" if unknown else "mandatory_results_incomplete"
                else:
                    try:
                        validate()
                        record.update(arbitrate(record["pin"]["eligible_npcs"], record["answers"], record["seed"]),
                                      reason=None)
                        if record["status"] == "SPEAKER_SELECTED":
                            record = await self.execute(wave, record, validate)
                    except LocalError as error:
                        record.update(status="PAUSED", speaker_id=None, reason=getattr(error, "code", "round_unavailable"))
            self.store(scope, record)
            return (self.latest(scope, cycle_id=record["id"]) or record) if permit else record

    async def execute(self, wave: Wave, record: dict, validate_pin: Callable[[dict | None], None]) -> dict:
        session, round_id, _ = wave.scope
        pin = record["pin"]
        config = ProviderConfig.model_validate(pin["roleplay_profile"])
        permit = wave.permit
        # Persist intent before entering the async roleplay boundary. A process interruption
        # can leave the outcome unknown, so a later inspection or retry cannot replay it.
        self.store(wave.scope, {**record, "status": "PAUSED", "speaker_id": None,
                                "reason": "execution_outcome_unknown", "execution": "started", "roleplay_dispatches": None})

        def validate_grant(grant: dict | None) -> None:
            if not grant or grant["id"] != wave.grant_id or grant["state"] not in ("active", "exhausted"):
                raise DecisionRequestError("Grant của Scheduler đã thay đổi.", 409, "grant_unavailable")

        def validate(state: dict | None) -> None:
            validate_pin(state)
            validate_grant(self.native.journal.grant(pin["profile_revision"]))
            current, missing, unknown = self.assess(record)
            if missing or unknown or current["answers"] != record["answers"] or current["attempts"] != record["attempts"]:
                raise DecisionRequestError("Scheduler evidence đã thay đổi.", 409, "evidence_invalidated")

        def reserve_roleplay(state: dict | None) -> None:
            validate(state)
            reservation = {"id": str(uuid4()), "dispatches": 1, "max_output_tokens": config.max_output_tokens,
                           "timeout_seconds": config.timeout_seconds, "speaker_id": record["speaker_id"]}
            with self.native.journal.transaction() as db:
                self.require_live_permit(permit, wave.scope, pin, wave.grant_id)
                validate_grant(self.native.journal.active(db, pin["profile_revision"]))
                claim = db.execute("""
                    UPDATE scheduler_live_claim SET roleplay_reservation=?
                    WHERE cycle_id=? AND permit_id=? AND permit_sha256=? AND roleplay_reservation IS NULL
                """, (json_bytes(reservation), record["id"], str(permit.id), permit.sha256))
                if claim.rowcount != 1:
                    raise DecisionRequestError("Ngân sách Roleplay đã dùng.", 409, "live_roleplay_budget_exceeded")

        failure = "roleplay_failed"
        dispatches = 0
        uncertain = False
        provider_failure = None
        try:
            async with aclosing(self.engine.run_sequential_turn(
                session, round_id, record["speaker_id"], pin["trigger_observers"],
                authoritative=True, validate_state=validate, pinned_config=config,
                reserve_dispatch=reserve_roleplay if permit else None,
                require_model_match=permit is not None,
            )) as events:
                async for event in events:
                    if event["type"] == "progress":
                        dispatches = event["api_calls"]
                    elif event["type"] == "done":
                        committed = event["round"]["events"][-1]
                        return {**record, "execution": "committed", "roleplay_dispatches": dispatches,
                                "generation_id": committed["generation_id"], "output_event_id": committed["id"]}
                    elif event["type"] == "error":
                        failure = event.get("validation_code", event["code"])
                        uncertain = permit is not None and event["stage"] == "provider"
                        provider_failure = event.get("provider_failure")
        except LocalError as error:
            failure = getattr(error, "code", "round_unavailable")
        return {**record, "status": "PAUSED", "speaker_id": None,
                "reason": "execution_outcome_unknown" if uncertain else failure,
                "execution": "started" if uncertain else "failed" if dispatches else None,
                "roleplay_dispatches": None if uncertain else dispatches,
                **({"provider_failure": provider_failure} if provider_failure else {})}
